"""Shared bounded HTTP response helpers for GitHub App installation calls.

For example, ``read_bounded_body(response, limit=MAX_GITHUB_BYTES)`` streams
response bytes without buffering unbounded payloads, and ``raise_for_status``
maps HTTP failures to redacted typed exceptions.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubHTTPError,
    GitHubNotInstalledError,
    GitHubRateLimitError,
)
from ishiban.github_reviews import (
    GitHubReviewConnection,
    has_unpushed_coderabbit_review,
)
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import httpx2

GITHUB_API_VERSION = "2022-11-28"
GITHUB_ACCEPT = "application/vnd.github+json"
MAX_GITHUB_BYTES = 2_097_152
MAX_AUTH_RESPONSE_BYTES = 262_144

HTTP_SUCCESS_MIN = 200
HTTP_SUCCESS_MAX = 300
HTTP_NOT_MODIFIED = 304
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_TOO_MANY_REQUESTS = 429


@dc.dataclass(frozen=True, slots=True)
class GitHubApiRequest:
    """Internal descriptor for one bounded installation-scoped HTTP request."""

    method: str
    path: str
    content: bytes | None = None
    extra_headers: dict[str, str] | None = None


class GitHubRateLimitSnapshot(msgspec.Struct, frozen=True):
    """Rate-limit headroom parsed from GitHub response headers."""

    remaining: int | None = None
    reset_at: str | None = None


class GitHubPR(msgspec.Struct, rename="camel"):
    """Bounded classification and inspector fields read from a GitHub PR."""

    title: str
    state: str
    is_draft: bool
    base_ref_name: str | None = None
    head_ref_name: str | None = None
    is_cross_repository: bool | None = None
    merged_at: str | None = None
    head_ref_oid: str | None = None
    reviews: GitHubReviewConnection | None = None

    @property
    def has_coderabbit_review(self) -> bool:
        """Evaluate review evidence from this single GraphQL response.

        Returns
        -------
        bool
            Whether CodeRabbit reviewed the current head of this active PR.
        """
        return has_unpushed_coderabbit_review(
            pr_state=self.state, head_ref_oid=self.head_ref_oid, reviews=self.reviews
        )


class GitHubDefaultBranchRef(msgspec.Struct, rename="camel"):
    """Default branch ref read alongside one GitHub repository selection."""

    name: str | None = None


class GitHubRepository(msgspec.Struct, rename="camel"):
    """Bounded repository and PR fields returned for one GraphQL alias."""

    default_branch_ref: GitHubDefaultBranchRef | None = None
    pull_request: GitHubPR | None = None


class GitHubError(msgspec.Struct):
    """Retain an error marker while ignoring its potentially private fields."""


class GitHubResult(msgspec.Struct):
    """GraphQL data with optional failures; errors are never logged verbatim."""

    data: dict[str, GitHubRepository | None] | None = None
    errors: list[GitHubError] | None = None


def parse_optional_int(raw: str | None) -> int | None:
    """Parse a non-negative integer HTTP header value when present.

    Returns
    -------
    int or None
        Parsed integer value, or ``None`` if absent or non-numeric.

    Examples
    --------
    >>> parse_optional_int("45")
    45
    """
    if raw is not None and raw.strip().isdigit():
        return int(raw.strip())
    return None


def rate_limit_from_headers(headers: httpx2.Headers) -> GitHubRateLimitSnapshot:
    """Extract rate-limit headroom metadata from HTTP response headers.

    Returns
    -------
    GitHubRateLimitSnapshot
        Remaining quota and reset header values if supplied by GitHub.
    """
    return GitHubRateLimitSnapshot(
        remaining=parse_optional_int(headers.get("x-ratelimit-remaining")),
        reset_at=headers.get("x-ratelimit-reset"),
    )


def is_rate_limit_response(response: httpx2.Response) -> bool:
    """Report whether an error response signals primary or secondary rate limit.

    Returns
    -------
    bool
        ``True`` for HTTP 429 or HTTP 403 carrying rate-limit exhaustion hints.
    """
    if response.status_code == HTTP_TOO_MANY_REQUESTS:
        return True
    if response.status_code != HTTP_FORBIDDEN:
        return False
    return (
        response.headers.get("x-ratelimit-remaining") == "0"
        or response.headers.get("retry-after") is not None
    )


def raise_for_status(
    response: httpx2.Response,
    *,
    allow_not_modified: bool = False,
    not_found_is_uninstalled: bool = False,
) -> None:
    """Map non-success GitHub HTTP responses to fixed redacted exceptions.

    Raises
    ------
    GitHubNotInstalledError
        On HTTP 404 when ``not_found_is_uninstalled`` is ``True``.

    Notes
    -----
    The rejected-response helper raises ``GitHubRateLimitError`` on exhausted
    quota, ``GitHubAppAuthError`` on authorization failures, and
    ``GitHubHTTPError`` on other non-success responses.
    """
    code = response.status_code
    if HTTP_SUCCESS_MIN <= code < HTTP_SUCCESS_MAX:
        return
    if allow_not_modified and code == HTTP_NOT_MODIFIED:
        return
    if not_found_is_uninstalled and code == HTTP_NOT_FOUND:
        message = "GitHub App installation was not found."
        raise GitHubNotInstalledError(message)
    _raise_rejected_response(response)


def _raise_rejected_response(response: httpx2.Response) -> typ.NoReturn:
    """Translate a rejected GitHub response without exposing response content.

    Raises
    ------
    GitHubRateLimitError
        When the response reports quota exhaustion.
    GitHubAppAuthError
        When authorization was rejected.
    GitHubHTTPError
        For every other non-success status.
    """
    if is_rate_limit_response(response):
        retry_after = parse_optional_int(response.headers.get("retry-after"))
        message = "GitHub installation rate limit exceeded."
        raise GitHubRateLimitError(message, retry_after_seconds=retry_after)
    if response.status_code in {HTTP_UNAUTHORIZED, HTTP_FORBIDDEN}:
        message = "GitHub installation authorization rejected."
        raise GitHubAppAuthError(message)
    message = "GitHub API request failed."
    raise GitHubHTTPError(message, status_code=response.status_code)


async def read_bounded_body(response: httpx2.Response, *, limit: int) -> bytes:
    """Stream response chunks up to ``limit`` bytes before decoding.

    Returns
    -------
    bytes
        Response payload bytes within ``limit``.

    Raises
    ------
    ProtocolError
        If the streamed body exceeds ``limit`` bytes.
    """
    if response.status_code == HTTP_NOT_MODIFIED:
        return b""
    chunks = bytearray()
    async for block in response.aiter_bytes():
        chunks.extend(block)
        if len(chunks) > limit:
            message = "GitHub response exceeds its bound."
            raise ProtocolError(message)
    return bytes(chunks)
