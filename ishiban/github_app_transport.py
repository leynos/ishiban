"""Bounded GitHub App HTTP transport partitioned by installation.

Owns ``GitHubAppTransport`` backed by ``InstallationTokenManager`` and
``ishiban.github_app_http``, enforcing deadlines and one ``401`` retry.
``ishiban.github_app_batch`` owns how one batch spans several installations.
"""

import asyncio
import dataclasses as dc
import time
import typing as typ

import httpx2
import msgspec

from ishiban.github_app_auth import InstallationInfo, InstallationTokenManager
from ishiban.github_app_batch import (
    BatchDeadline,
    decode_group_result,
    graphql_path,
    read_by_installation,
)
from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubAppConfig,
    GitHubHTTPError,
    GitHubRateLimitError,
)
from ishiban.github_app_diagnostics import (
    log_rate_limit,
    measured_batch,
    measured_token_retry,
)
from ishiban.github_app_http import (
    GITHUB_ACCEPT,
    GITHUB_API_VERSION,
    HTTP_UNAUTHORIZED,
    MAX_GITHUB_BYTES,
    GitHubApiRequest,
    GitHubGraphQLResponse,
    GitHubRESTResponse,
    GitHubResult,
    raise_for_status,
    rate_limit_from_headers,
    read_bounded_body,
    require_relative_rest_path,
)
from ishiban.github_query import build_group_query

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from joserfc.jwk import RSAKey

CONNECT_TIMEOUT_SECONDS = 10.0
TOTAL_TIMEOUT_SECONDS = 45.0
MAX_CONCURRENT_PER_INSTALLATION = 2


@dc.dataclass(frozen=True, slots=True)
class TransportClocks:
    """Separate epoch time for tokens from elapsed time for batch deadlines.

    Wall-clock corrections must not move a deadline, so never share one source.
    """

    wall: cabc.Callable[[], float] = time.time
    monotonic: cabc.Callable[[], float] = time.monotonic


class GitHubAppTransport:
    """Bounded async HTTPS client authenticating as a GitHub App installation."""

    def __init__(
        self,
        config: GitHubAppConfig,
        private_key: RSAKey,
        *,
        http_transport: httpx2.AsyncBaseTransport | None = None,
        clocks: TransportClocks | None = None,
    ) -> None:
        """Create one bounded client and memory-only installation token manager."""
        clocks = clocks or TransportClocks()
        self.app_id = config.app_id
        self.api_base_url = config.api_base_url
        timeout = httpx2.Timeout(TOTAL_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
        self._client = httpx2.AsyncClient(
            base_url=config.api_base_url,
            timeout=timeout,
            follow_redirects=False,
            verify=True,
            transport=http_transport,
        )
        self._tokens = InstallationTokenManager(
            config, private_key, client=self._client, clock=clocks.wall
        )
        self._monotonic = clocks.monotonic
        self._semaphores: dict[int, asyncio.Semaphore] = {}

    async def close(self) -> None:
        """Close the underlying ``httpx2.AsyncClient`` connection pool."""
        await self._client.aclose()

    async def list_installations(self) -> tuple[InstallationInfo, ...]:
        """Return active and suspended installations for the configured App.

        Returns
        -------
        tuple[InstallationInfo, ...]
            Non-secret installation descriptors.
        """
        async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
            return await self._tokens.list_installations()

    def _semaphore_for(self, installation_id: int) -> asyncio.Semaphore:
        """Return the per-installation concurrency limiter (max 2 in flight).

        Returns
        -------
        asyncio.Semaphore
            Bounded concurrency semaphore for ``installation_id``.
        """
        semaphore = self._semaphores.get(installation_id)
        if semaphore is None:
            semaphore = asyncio.Semaphore(MAX_CONCURRENT_PER_INSTALLATION)
            self._semaphores[installation_id] = semaphore
        return semaphore

    async def _send_with_single_retry(
        self,
        installation_id: int,
        request: GitHubApiRequest,
    ) -> tuple[int, bytes, httpx2.Headers]:
        """Send a bounded request with one ``401`` retry; attempt errors propagate.

        Returns
        -------
        tuple[int, bytes, httpx2.Headers]
            HTTP status code, bounded body bytes, and response headers.

        Raises
        ------
        GitHubAppAuthError
            If authentication still fails after one forced token refresh.

        """
        token, result = await self._send_authorized(installation_id, request)
        if result is None:
            with measured_token_retry():
                _, result = await self._send_authorized(
                    installation_id, request, rejected_token=token
                )
                if result is None:
                    message = "GitHub installation authorization rejected."
                    raise GitHubAppAuthError(message)
        return result

    async def _send_authorized(
        self,
        installation_id: int,
        request: GitHubApiRequest,
        *,
        rejected_token: str | None = None,
    ) -> tuple[str, tuple[int, bytes, httpx2.Headers] | None]:
        """Send once, with a new token when ``rejected_token`` was refused.

        Returns
        -------
        tuple[str, tuple[int, bytes, httpx2.Headers] or None]
            The token used and the response, or ``None`` for a first ``401``.
        """
        is_retry = rejected_token is not None
        async with self._semaphore_for(installation_id):
            token = await self._tokens.get_token(
                installation_id, force_refresh=is_retry, rejected_token=rejected_token
            )
            return token, await self._send_attempt(
                request, token, retry_unauthorized=not is_retry
            )

    async def _send_attempt(
        self,
        request: GitHubApiRequest,
        token: str,
        *,
        retry_unauthorized: bool,
    ) -> tuple[int, bytes, httpx2.Headers] | None:
        """Send one bounded request; return ``None`` only for the first 401.

        Returns
        -------
        tuple[int, bytes, httpx2.Headers] or None
            HTTP status, bounded body and headers, or a first-401 retry signal.

        Raises
        ------
        TimeoutError
            If the request exceeds its deadline.
        GitHubHTTPError
            If ``httpx2`` reports a transport failure.
        """
        headers = {
            "Accept": GITHUB_ACCEPT,
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "Authorization": f"Bearer {token}",
        }
        if request.extra_headers:
            headers.update(request.extra_headers)
        try:
            async with self._client.stream(
                request.method,
                request.path,
                content=request.content,
                headers=headers,
            ) as response:
                if response.status_code == HTTP_UNAUTHORIZED and retry_unauthorized:
                    return None
                await raise_for_status(response, allow_not_modified=True)
                body = await read_bounded_body(response, limit=MAX_GITHUB_BYTES)
                return response.status_code, body, response.headers
        except httpx2.TimeoutException as error:
            message = "GitHub API request timed out."
            raise TimeoutError(message) from error
        except httpx2.HTTPError as error:
            message = "GitHub API transport failed."
            raise GitHubHTTPError(message) from error

    async def execute_graphql(
        self,
        owner: str,
        query: str,
        *,
        variables: cabc.Mapping[str, object] | None = None,
    ) -> GitHubGraphQLResponse:
        """Execute one GraphQL query under ``owner``'s installation token.

        Returns
        -------
        GitHubGraphQLResponse
            Raw bounded GraphQL response bytes and rate-limit metadata.
        """
        async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
            installation_id = await self._tokens.resolve_installation_id(owner)
            return await self._execute_graphql_for_installation(
                installation_id, query, variables=variables
            )

    async def _execute_graphql_for_installation(
        self,
        installation_id: int,
        query: str,
        *,
        variables: cabc.Mapping[str, object] | None = None,
    ) -> GitHubGraphQLResponse:
        """Execute one GraphQL query against a resolved ``installation_id``.

        Returns
        -------
        GitHubGraphQLResponse
            Raw bounded GraphQL response bytes and rate-limit metadata.
        """
        payload: dict[str, object] = {"query": query}
        if variables is not None:
            payload["variables"] = dict(variables)
        request = GitHubApiRequest(
            method="POST",
            path=graphql_path(str(self._client.base_url)),
            content=msgspec.json.encode(payload),
            extra_headers={"Content-Type": "application/json"},
        )
        _status, body, headers = await self._send_with_single_retry(
            installation_id, request
        )
        return GitHubGraphQLResponse(
            body=body, rate_limit=rate_limit_from_headers(headers)
        )

    async def get_rest(
        self,
        owner: str,
        path: str,
        *,
        etag: str | None = None,
    ) -> GitHubRESTResponse:
        """Send one bounded conditional REST ``GET`` under ``owner``'s installation.

        Returns
        -------
        GitHubRESTResponse
            HTTP status (including ``304``), bounded body, ETag, and headroom.
        """
        require_relative_rest_path(path)
        async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
            installation_id = await self._tokens.resolve_installation_id(owner)
            extra_headers = {"If-None-Match": etag} if etag else None
            status, body, headers = await self._send_with_single_retry(
                installation_id,
                GitHubApiRequest(method="GET", path=path, extra_headers=extra_headers),
            )
        return GitHubRESTResponse(
            status_code=status,
            body=body,
            etag=headers.get("etag"),
            rate_limit=rate_limit_from_headers(headers),
        )

    async def _read_installation_group(
        self,
        installation_id: int,
        items: list[tuple[int, str]],
        known_defaults: cabc.Mapping[str, str] | None,
    ) -> GitHubResult:
        """Decode one installation's bounded GraphQL response.

        Returns
        -------
        GitHubResult
            PR data and error markers for this installation.

        Raises
        ------
        GitHubRateLimitError
            When GitHub refused the query and returned no aliases.
        """
        query = build_group_query(items, known_defaults)
        response = await self._execute_graphql_for_installation(installation_id, query)
        remaining = response.rate_limit.remaining
        decoded = decode_group_result(response.body, remaining=remaining)
        if decoded.partial_failure == "rate_limited":
            log_rate_limit(retry_after_seconds=None, remaining=remaining)
            if not decoded.data:
                message = "GitHub installation GraphQL request rate limited."
                raise GitHubRateLimitError(message)
        return decoded

    async def read_pr_batch(
        self,
        urls: list[str],
        *,
        known_defaults: cabc.Mapping[str, str] | None = None,
        budget_seconds: float | None = None,
    ) -> tuple[GitHubResult, int]:
        """Query PR metadata partitioned strictly by GitHub App installation.

        ``budget_seconds`` can shorten the total timeout but never extend it.

        Returns
        -------
        tuple[GitHubResult, int]
            Merged result and transport/quota code (``0`` complete, ``1``
            partial). Inspect ``result.errors`` and ``result.partial_failure``
            for incomplete GraphQL data inside HTTP 200 responses.
        """
        budget = TOTAL_TIMEOUT_SECONDS
        if budget_seconds is not None:
            budget = min(budget, budget_seconds)

        async def read_group(
            installation_id: int, items: list[tuple[int, str]]
        ) -> GitHubResult:
            return await self._read_installation_group(
                installation_id, items, known_defaults
            )

        read = read_by_installation(
            urls,
            resolve_installation_id=self._tokens.resolve_installation_id,
            read_group=read_group,
            deadline=BatchDeadline(self._monotonic() + budget, self._monotonic),
        )
        return await measured_batch(urls, read, monotonic=self._monotonic)
