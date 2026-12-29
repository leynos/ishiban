"""RS256 GitHub App JWT signing and in-memory installation token lifecycle.

For example, ``build_app_jwt(6169224, key)`` signs a short-lived JWT.
The token manager keeps one-hour installation tokens in memory only.
"""

import asyncio
import dataclasses as dc
import datetime as dt
import time
import typing as typ

import httpx2
import msgspec
from joserfc import jwt
from joserfc.errors import JoseError

from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubAppConfig,
    GitHubHTTPError,
    GitHubNotInstalledError,
)
from ishiban.github_app_http import (
    GITHUB_ACCEPT,
    GITHUB_API_VERSION,
    MAX_AUTH_RESPONSE_BYTES,
    raise_for_status,
    read_bounded_body,
)
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from joserfc.jwk import RSAKey

JWT_CLOCK_DRIFT_SECONDS = 60
JWT_EXPIRY_SECONDS = 540
TOKEN_REFRESH_MARGIN_SECONDS = 300.0
INSTALLATIONS_TTL_SECONDS = 1800.0
MAX_INSTALLATION_PAGES = 100
INSTALLATIONS_PER_PAGE = 100


class InstallationInfo(msgspec.Struct, frozen=True):
    """Non-secret metadata for one active or suspended GitHub App installation."""

    installation_id: int
    account_login: str
    account_type: str
    repository_selection: str
    is_suspended: bool


class _WireAccount(msgspec.Struct):
    """Minimal account fields decoded from ``GET /app/installations``."""

    login: str
    type: str = "User"


class _WireInstallation(msgspec.Struct):
    """Minimal installation fields decoded from ``GET /app/installations``."""

    id: int
    account: _WireAccount
    repository_selection: str = "all"
    suspended_at: str | None = None


class _WireAccessToken(msgspec.Struct):
    """One-hour installation access token response payload."""

    token: str
    expires_at: str


@dc.dataclass(frozen=True, slots=True)
class _CachedToken:
    """In-memory installation bearer token and its epoch expiry timestamp."""

    token: str
    expires_at_epoch: float


def _installation_info(entry: _WireInstallation) -> InstallationInfo:
    """Normalize one wire entry to owner routing facts.

    Returns
    -------
    InstallationInfo
        Lowercased owner identity and installation state.
    """
    return InstallationInfo(
        installation_id=entry.id,
        account_login=entry.account.login.lower(),
        account_type=entry.account.type,
        repository_selection=entry.repository_selection,
        is_suspended=entry.suspended_at is not None,
    )


def build_app_jwt(
    app_id: int,
    private_key: RSAKey,
    *,
    now: int | None = None,
) -> str:
    """Mint an RS256 GitHub App JWT with a 10-minute total validity window.

    ``iat`` is backdated by 60 seconds for clock drift and ``exp`` sits 540
    seconds ahead of ``now``, keeping ``exp - iat == 600`` within GitHub's
    maximum lifetime.

    Returns
    -------
    str
        Compact RS256-signed JWT string for ``Authorization: Bearer``.

    Raises
    ------
    GitHubAppAuthError
        If ``app_id`` is non-positive, ``private_key`` is not private, or
        signing fails.

    Examples
    --------
    >>> from joserfc.jwk import RSAKey
    >>> token = build_app_jwt(6169224, RSAKey.generate_key(2048), now=1700000000)
    >>> len(token.split("."))
    3
    """
    if app_id <= 0 or not private_key.is_private:
        message = "GitHub App JWT requires a positive app_id and private RSA key."
        raise GitHubAppAuthError(message)
    current = int(time.time()) if now is None else now
    claims = {
        "iss": str(app_id),
        "iat": current - JWT_CLOCK_DRIFT_SECONDS,
        "exp": current + JWT_EXPIRY_SECONDS,
    }
    try:
        return jwt.encode(
            {"alg": "RS256"},
            claims,
            private_key,
            algorithms=["RS256"],
        )
    except (JoseError, ValueError, TypeError) as error:
        message = "Unable to sign GitHub App JWT."
        raise GitHubAppAuthError(message) from error


def _parse_iso_epoch(raw: str) -> float:
    """Parse an ISO-8601 UTC timestamp into a POSIX epoch float.

    Returns
    -------
    float
        UTC POSIX timestamp in seconds.

    Raises
    ------
    ProtocolError
        If ``raw`` is not a valid timezone-aware ISO-8601 timestamp.
    """
    normalized = raw.removesuffix("Z") + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError as error:
        message = "GitHub installation token expiry timestamp is invalid."
        raise ProtocolError(message) from error
    if parsed.tzinfo is None:
        message = "GitHub installation token expiry timestamp lacks timezone."
        raise ProtocolError(message)
    return parsed.timestamp()


class InstallationTokenManager:
    """Discover App installations and manage memory-only ``ghs_*`` tokens.

    Tokens are never written to disk or logs. Concurrent misses for the same
    ``installation_id`` coalesce behind a per-installation ``asyncio.Lock``.
    """

    def __init__(
        self,
        config: GitHubAppConfig,
        private_key: RSAKey,
        *,
        client: httpx2.AsyncClient,
        clock: cabc.Callable[[], float] | None = None,
    ) -> None:
        """Bind App config, validated RSA key, HTTP client, and wall clock."""
        self._config = config
        self._private_key = private_key
        self._client = client
        self._clock = time.time if clock is None else clock
        self._installations_lock = asyncio.Lock()
        self._installations_loaded = False
        self._installations: tuple[InstallationInfo, ...] = ()
        self._installations_by_owner: dict[str, InstallationInfo] = {}
        self._installations_expires_at: float = 0.0
        self._token_locks: dict[int, asyncio.Lock] = {}
        self._tokens: dict[int, _CachedToken] = {}

    def _app_headers(self) -> dict[str, str]:
        """Build headers carrying a freshly signed RS256 App JWT.

        Returns
        -------
        dict[str, str]
            HTTP headers authorized as the GitHub App.
        """
        app_jwt = build_app_jwt(
            self._config.app_id, self._private_key, now=int(self._clock())
        )
        return {
            "Accept": GITHUB_ACCEPT,
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "Authorization": f"Bearer {app_jwt}",
        }

    def _has_fresh_installations(self, now: float) -> bool:
        """Report whether cached installations are still within their TTL.

        Returns
        -------
        bool
            ``True`` when cached installations are non-empty and unexpired.
        """
        return self._installations_loaded and now < self._installations_expires_at

    def _fresh_cached_token(
        self, installation_id: int, *, force_refresh: bool
    ) -> str | None:
        """Return a fresh cached installation token when reusable.

        Returns
        -------
        str or None
            Cached bearer token when outside the proactive refresh margin.
        """
        if force_refresh:
            return None
        cached = self._tokens.get(installation_id)
        if cached is None:
            return None
        margin = cached.expires_at_epoch - TOKEN_REFRESH_MARGIN_SECONDS
        return cached.token if self._clock() < margin else None

    async def _request_auth_bytes(self, method: str, path: str) -> bytes:
        """Send one bounded App-JWT request and return validated bytes.

        Returns
        -------
        bytes
            Raw JSON response body.

        Raises
        ------
        TimeoutError
            If the HTTP request exceeds its deadline.
        GitHubHTTPError
            If the HTTP client raises a transport failure.
        """
        try:
            async with self._client.stream(
                method, path, headers=self._app_headers()
            ) as response:
                await raise_for_status(response, not_found_is_uninstalled=True)
                return await read_bounded_body(response, limit=MAX_AUTH_RESPONSE_BYTES)
        except httpx2.TimeoutException as error:
            message = "GitHub App auth request timed out."
            raise TimeoutError(message) from error
        except httpx2.HTTPError as error:
            message = "GitHub App auth transport request failed."
            raise GitHubHTTPError(message) from error

    async def _discover_installations(self) -> list[_WireInstallation]:
        """Read bounded discovery pages before publishing a fresh owner map.

        Returns
        -------
        list[_WireInstallation]
            All installation entries from the bounded page sequence.

        Raises
        ------
        ProtocolError
            If discovery reaches the page limit without a final short page.
        """
        decoded: list[_WireInstallation] = []
        for page in range(1, MAX_INSTALLATION_PAGES + 1):
            payload = await self._request_auth_bytes(
                "GET",
                f"/app/installations?per_page={INSTALLATIONS_PER_PAGE}&page={page}",
            )
            page_items = msgspec.json.decode(payload, type=list[_WireInstallation])
            decoded.extend(page_items)
            if len(page_items) < INSTALLATIONS_PER_PAGE:
                return decoded
        message = "GitHub App installation discovery exceeds its page bound."
        raise ProtocolError(message)

    async def list_installations(
        self, *, force_refresh: bool = False
    ) -> tuple[InstallationInfo, ...]:
        """Return cached or freshly discovered installations for this App.

        Returns
        -------
        tuple[InstallationInfo, ...]
            Non-secret installation descriptors for ``self._config.app_id``.
        """
        async with self._installations_lock:
            if not force_refresh and self._has_fresh_installations(self._clock()):
                return self._installations
            items = tuple(
                _installation_info(entry)
                for entry in await self._discover_installations()
            )
            self._installations = items
            self._installations_loaded = True
            self._installations_by_owner = {item.account_login: item for item in items}
            self._installations_expires_at = self._clock() + INSTALLATIONS_TTL_SECONDS
            return items

    async def resolve_installation_id(self, owner: str) -> int:
        """Resolve a repository owner login to an active ``installation_id``.

        Returns
        -------
        int
            Active GitHub App installation identifier for ``owner``.

        Raises
        ------
        GitHubNotInstalledError
            If ``owner`` has no installation or its installation is suspended.
        """
        normalized = owner.strip().lower()
        if not normalized:
            message = "GitHub repository owner is missing."
            raise GitHubNotInstalledError(message)
        await self.list_installations()
        info = self._installations_by_owner.get(normalized)
        if info is None or info.is_suspended:
            message = "GitHub App is not actively installed for this owner."
            raise GitHubNotInstalledError(message)
        return info.installation_id

    async def get_token(
        self,
        installation_id: int,
        *,
        force_refresh: bool = False,
        rejected_token: str | None = None,
    ) -> str:
        """Return a fresh memory-only installation access token.

        Reuses a cached token while ``now < expires_at - 300`` unless
        ``force_refresh`` is set. Concurrent misses for the same installation
        wait on one per-installation lock so only one mint occurs.

        Returns
        -------
        str
            One-hour GitHub App installation access token (``ghs_*``).

        Raises
        ------
        ProtocolError
            If GitHub returns an empty token or invalid expiry timestamp.
        """
        observed = self._tokens.get(installation_id)
        prior_token = rejected_token or (observed.token if observed else None)
        lock = self._token_locks.setdefault(installation_id, asyncio.Lock())
        async with lock:
            reusable = self._fresh_cached_token(installation_id, force_refresh=False)
            should_reuse = not force_refresh or reusable != prior_token
            if reusable is not None and should_reuse:
                return reusable
            payload = await self._request_auth_bytes(
                "POST", f"/app/installations/{installation_id}/access_tokens"
            )
            decoded = msgspec.json.decode(payload, type=_WireAccessToken)
            if not decoded.token:
                message = "GitHub returned an empty installation token."
                raise ProtocolError(message)
            expires_at_epoch = _parse_iso_epoch(decoded.expires_at)
            self._tokens[installation_id] = _CachedToken(
                token=decoded.token,
                expires_at_epoch=expires_at_epoch,
            )
            return decoded.token
