"""Bounded GitHub App HTTP transport partitioned by installation.

Owns ``GitHubAppTransport`` (GraphQL, REST, ``read_pr_batch``), backed by
``InstallationTokenManager`` and ``ishiban.github_app_http``. Partitions PR
lookups, enforces deadlines, retries one ``401``, and logs bounded timing.
"""

import asyncio
import time
import typing as typ

import httpx2
import msgspec

from ishiban.github_app_auth import (
    InstallationInfo,
    InstallationTokenManager,
)
from ishiban.github_app_batch import (
    group_urls_by_installation,
    installation_batches,
    merge_group_result,
    raise_if_no_accessible_data,
    require_installed_group,
)
from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubAppConfig,
    GitHubAppError,
    GitHubHTTPError,
    GitHubRateLimitError,
)
from ishiban.github_app_diagnostics import (
    batch_outcome,
    failure_category,
    log_batch_timing,
)
from ishiban.github_app_http import (
    GITHUB_ACCEPT,
    GITHUB_API_VERSION,
    HTTP_UNAUTHORIZED,
    MAX_GITHUB_BYTES,
    GitHubApiRequest,
    GitHubGraphQLResponse,
    GitHubRepository,
    GitHubRESTResponse,
    GitHubResult,
    raise_for_status,
    rate_limit_from_headers,
    read_bounded_body,
    require_relative_rest_path,
)
from ishiban.github_query import build_group_query
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from joserfc.jwk import RSAKey

CONNECT_TIMEOUT_SECONDS = 10.0
TOTAL_TIMEOUT_SECONDS = 45.0
MAX_CONCURRENT_PER_INSTALLATION = 2


class GitHubAppTransport:
    """Bounded async HTTPS client authenticating as a GitHub App installation."""

    def __init__(
        self,
        config: GitHubAppConfig,
        private_key: RSAKey,
        *,
        http_transport: httpx2.AsyncBaseTransport | None = None,
        clock: cabc.Callable[[], float] | None = None,
    ) -> None:
        """Create one bounded client and memory-only installation token manager."""
        timeout = httpx2.Timeout(TOTAL_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
        self._client = httpx2.AsyncClient(
            base_url=config.api_base_url,
            timeout=timeout,
            follow_redirects=False,
            verify=True,
            transport=http_transport,
        )
        self._tokens = InstallationTokenManager(
            config, private_key, client=self._client, clock=clock
        )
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
        semaphore = self._semaphore_for(installation_id)
        rejected_token: str | None = None
        for attempt in range(2):
            token = await self._tokens.get_token(
                installation_id,
                force_refresh=attempt == 1,
                rejected_token=rejected_token,
            )
            result = await self._send_attempt(
                semaphore, request, token, retry_unauthorized=attempt == 0
            )
            if result is not None:
                return result
            rejected_token = token
        message = "GitHub installation authorization rejected."
        raise GitHubAppAuthError(message)

    async def _send_attempt(
        self,
        semaphore: asyncio.Semaphore,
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
        async with semaphore:
            try:
                async with self._client.stream(
                    request.method,
                    request.path,
                    content=request.content,
                    headers=headers,
                ) as response:
                    if response.status_code == HTTP_UNAUTHORIZED and retry_unauthorized:
                        return None
                    raise_for_status(response, allow_not_modified=True)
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
            path="/graphql",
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
            PR data and error markers for only this installation.

        Raises
        ------
        GitHubRateLimitError
            If GraphQL reports errors with zero remaining quota.
        """
        query = build_group_query(items, known_defaults)
        response = await self._execute_graphql_for_installation(installation_id, query)
        decoded = msgspec.json.decode(response.body, type=GitHubResult)
        if decoded.errors and response.rate_limit.remaining == 0:
            message = "GitHub installation GraphQL quota exhausted."
            raise GitHubRateLimitError(message, retry_after_seconds=None)
        return decoded

    async def read_pr_batch(
        self,
        urls: list[str],
        *,
        known_defaults: cabc.Mapping[str, str] | None = None,
        deadline: float | None = None,
    ) -> tuple[GitHubResult, int]:
        """Query PR metadata partitioned strictly by GitHub App installation.

        Returns
        -------
        tuple[GitHubResult, int]
            Merged GraphQL result and ``0`` (complete) or ``1`` (partial).

        Raises
        ------
        asyncio.CancelledError
            If cancelled by the caller; in-flight HTTP work is cancelled.
        """
        started_at, outcome = time.monotonic(), "error"
        try:
            cap = asyncio.get_running_loop().time() + TOTAL_TIMEOUT_SECONDS
            limit = cap if deadline is None else min(cap, deadline)
            result = await self._read_pr_batch_unmeasured(
                urls, known_defaults, deadline=limit
            )
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except BaseException as error:
            outcome = failure_category(error, fallback="error")
            raise
        else:
            outcome = batch_outcome(urls, result)
            return result
        finally:
            log_batch_timing(started_at, outcome)

    async def _read_pr_batch_unmeasured(
        self,
        urls: list[str],
        known_defaults: cabc.Mapping[str, str] | None,
        *,
        deadline: float,
    ) -> tuple[GitHubResult, int]:
        """Merge available installation data under the caller's deadline.

        Returns
        -------
        tuple[GitHubResult, int]
            Available data and a partial installation-failure code.
        """
        async with asyncio.timeout_at(deadline):
            groups, has_uninstalled = await group_urls_by_installation(
                urls, self._tokens.resolve_installation_id
            )
        require_installed_group(groups, has_uninstalled=has_uninstalled)
        merged_data: dict[str, GitHubRepository | None] = {}
        merged_errors = []
        partial = has_uninstalled
        first_error: Exception | None = None
        for install_id, items in installation_batches(groups):
            if asyncio.get_running_loop().time() >= deadline:
                partial = True
                message = "GitHub batch deadline exceeded."
                first_error = first_error or TimeoutError(message)
                break
            try:
                async with asyncio.timeout_at(deadline):
                    decoded = await self._read_installation_group(
                        install_id, items, known_defaults
                    )
            except (
                GitHubAppError,
                TimeoutError,
                ProtocolError,
                msgspec.DecodeError,
            ) as error:
                partial = True
                first_error = first_error or error
                if asyncio.get_running_loop().time() >= deadline:
                    break
                continue
            merge_group_result(merged_data, merged_errors, decoded)
        raise_if_no_accessible_data(merged_data, first_error)
        fallback_failure = failure_category(first_error) if first_error else None
        partial_failure = "not_installed" if has_uninstalled else fallback_failure
        return GitHubResult(
            data=merged_data,
            errors=merged_errors or None,
            partial_failure=partial_failure,
        ), int(partial)
