"""Bounded GitHub App HTTP transport partitioned by installation."""

import asyncio
import dataclasses as dc
import typing as typ

import httpx2
import msgspec

from ishiban.github_app_auth import (
    InstallationInfo,
    InstallationTokenManager,
)
from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubAppConfig,
    GitHubAppError,
    GitHubHTTPError,
    GitHubNotInstalledError,
)
from ishiban.github_app_http import (
    GITHUB_ACCEPT,
    GITHUB_API_VERSION,
    HTTP_UNAUTHORIZED,
    MAX_GITHUB_BYTES,
    GitHubError,
    GitHubRateLimitSnapshot,
    GitHubRepository,
    GitHubResult,
    raise_for_status,
    rate_limit_from_headers,
    read_bounded_body,
)
from ishiban.github_query import build_group_query, pr_owner
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from joserfc.jwk import RSAKey

CONNECT_TIMEOUT_SECONDS = 10.0
TOTAL_TIMEOUT_SECONDS = 45.0
MAX_CONCURRENT_PER_INSTALLATION = 2


class GitHubGraphQLResponse(msgspec.Struct, frozen=True):
    """Bounded GraphQL payload bytes and installation rate-limit snapshot."""

    body: bytes
    rate_limit: GitHubRateLimitSnapshot


class GitHubRESTResponse(msgspec.Struct, frozen=True):
    """Bounded REST payload bytes, optional ETag, and rate-limit snapshot."""

    status_code: int
    body: bytes
    etag: str | None
    rate_limit: GitHubRateLimitSnapshot


@dc.dataclass(frozen=True, slots=True)
class _ApiRequest:
    """Internal descriptor for one bounded installation-scoped HTTP request."""

    method: str
    path: str
    content: bytes | None = None
    extra_headers: dict[str, str] | None = None


def _merge_group_result(
    data: dict[str, GitHubRepository | None],
    errors: list[GitHubError],
    decoded: GitHubResult,
) -> None:
    """Accumulate only the accessible data and error markers from one group."""
    data.update(decoded.data or {})
    errors.extend(decoded.errors or [])


def _require_installed_group(
    groups: dict[int, list[tuple[int, str]]], *, has_uninstalled: bool
) -> None:
    """Reject a batch whose every requested owner lacks an installation.

    Raises
    ------
    GitHubNotInstalledError
        If no requested owner has an active installation.
    """
    if has_uninstalled and not groups:
        message = "No active GitHub App installation covers requested PRs."
        raise GitHubNotInstalledError(message)


def _raise_if_no_accessible_data(
    data: dict[str, GitHubRepository | None], first_error: Exception | None
) -> None:
    """Preserve the first group failure when no group supplied PR data."""
    if not data and first_error is not None:
        raise first_error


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
        request: _ApiRequest,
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
        for attempt in range(2):
            token = await self._tokens.get_token(
                installation_id, force_refresh=attempt == 1
            )
            result = await self._send_attempt(
                semaphore, request, token, retry_unauthorized=attempt == 0
            )
            if result is not None:
                return result
        message = "GitHub installation authorization rejected."
        raise GitHubAppAuthError(message)

    async def _send_attempt(
        self,
        semaphore: asyncio.Semaphore,
        request: _ApiRequest,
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
        request = _ApiRequest(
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
        installation_id = await self._tokens.resolve_installation_id(owner)
        extra_headers = {"If-None-Match": etag} if etag else None
        status, body, headers = await self._send_with_single_retry(
            installation_id,
            _ApiRequest(method="GET", path=path, extra_headers=extra_headers),
        )
        return GitHubRESTResponse(
            status_code=status,
            body=body,
            etag=headers.get("etag"),
            rate_limit=rate_limit_from_headers(headers),
        )

    async def _group_urls_by_installation(
        self, urls: list[str]
    ) -> tuple[dict[int, list[tuple[int, str]]], bool]:
        """Partition indexed PR URLs strictly by resolved ``installation_id``.

        Returns
        -------
        tuple[dict[int, list[tuple[int, str]]], bool]
            Mapping of ``installation_id`` to indexed URLs and whether any owner
            was uninstalled.
        """
        groups: dict[int, list[tuple[int, str]]] = {}
        has_uninstalled = False
        for index, url in enumerate(urls):
            owner = pr_owner(url)
            try:
                install_id = await self._tokens.resolve_installation_id(owner)
            except GitHubNotInstalledError:
                has_uninstalled = True
                continue
            groups.setdefault(install_id, []).append((index, url))
        return groups, has_uninstalled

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
        """
        query = build_group_query(items, known_defaults)
        response = await self._execute_graphql_for_installation(installation_id, query)
        return msgspec.json.decode(response.body, type=GitHubResult)

    async def read_pr_batch(
        self,
        urls: list[str],
        *,
        known_defaults: cabc.Mapping[str, str] | None = None,
    ) -> tuple[GitHubResult, int]:
        """Query PR metadata partitioned strictly by GitHub App installation.

        Implements ``GitHubTransport`` for ``read_pull_requests``. Accessible
        siblings are merged under their original ``p{index}`` aliases while
        uninstalled owners mark the batch partial (non-zero return code).
        The guard raises ``GitHubNotInstalledError`` if no owner is installed.

        Returns
        -------
        tuple[GitHubResult, int]
            Merged GraphQL result and ``0`` when complete or ``1`` when partial.

        """
        groups, has_uninstalled = await self._group_urls_by_installation(urls)
        _require_installed_group(groups, has_uninstalled=has_uninstalled)
        merged_data: dict[str, GitHubRepository | None] = {}
        merged_errors = []
        partial = has_uninstalled
        first_error: Exception | None = None
        for install_id, items in groups.items():
            try:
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
                continue
            _merge_group_result(merged_data, merged_errors, decoded)
        _raise_if_no_accessible_data(merged_data, first_error)
        return (
            GitHubResult(data=merged_data, errors=merged_errors or None),
            int(partial),
        )
