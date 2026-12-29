"""Partition PR batches by GitHub App installation and merge their results.

``GitHubAppTransport.read_pr_batch`` in ``ishiban.github_app_transport`` is the
only production caller. ``read_by_installation`` owns the batch policy: it
groups indexed PR URLs, reads each group under one deadline, then merges what
succeeded. Aliases keep their original index throughout, so one failed
installation cannot lose or misplace its siblings' facts. For example,
``graphql_path("https://api.github.com")`` returns ``"/graphql"``.

This module opens no connection; the caller supplies the installation resolver,
the group reader and the clock.
"""

import asyncio
import dataclasses as dc
import typing as typ
import urllib.parse

import msgspec

from ishiban.github_app_config import (
    GitHubAppError,
    GitHubNotInstalledError,
    GitHubRateLimitError,
)
from ishiban.github_app_diagnostics import failure_category, log_rate_limit
from ishiban.github_app_http import GitHubResult
from ishiban.github_app_limits import pr_quota_refused
from ishiban.github_query import pr_owner
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_http import GitHubError, GitHubRepository

    type GroupReader = cabc.Callable[
        [int, list[tuple[int, str]]], cabc.Awaitable[GitHubResult]
    ]


@dc.dataclass(frozen=True, slots=True)
class BatchDeadline:
    """Bind an absolute expiry to the monotonic clock that produced it."""

    expires_at: float
    monotonic: cabc.Callable[[], float]

    def remaining(self) -> float:
        """Return the seconds left, which are zero or negative after expiry.

        Returns
        -------
        float
            Seconds until expiry.
        """
        return self.expires_at - self.monotonic()


async def group_urls_by_installation(
    urls: list[str], resolve_installation_id: cabc.Callable[[str], cabc.Awaitable[int]]
) -> tuple[dict[int, list[tuple[int, str]]], bool]:
    """Partition indexed PR URLs by installation without dropping aliases.

    Returns
    -------
    tuple[dict[int, list[tuple[int, str]]], bool]
        Installation groups and whether any owner was uninstalled.
    """
    groups: dict[int, list[tuple[int, str]]] = {}
    has_uninstalled = False
    for index, url in enumerate(urls):
        try:
            install_id = await resolve_installation_id(pr_owner(url))
        except GitHubNotInstalledError:
            has_uninstalled = True
            continue
        groups.setdefault(install_id, []).append((index, url))
    return groups, has_uninstalled


def merge_group_result(
    data: dict[str, GitHubRepository | None],
    errors: list[GitHubError],
    decoded: GitHubResult,
    *,
    group_failure: str | None = None,
) -> str | None:
    """Accumulate available data and error markers from one installation.

    Returns
    -------
    str or None
        The first partial-failure category seen across merged groups.
    """
    data.update(decoded.data or {})
    errors.extend(decoded.errors or [])
    return group_failure or decoded.partial_failure


def installation_batches(
    groups: dict[int, list[tuple[int, str]]], *, limit: int = 40
) -> cabc.Iterator[tuple[int, list[tuple[int, str]]]]:
    """Yield installation-isolated PR chunks without changing caller aliases.

    Yields
    ------
    tuple[int, list[tuple[int, str]]]
        Installation ID and at most ``limit`` indexed PR URLs.
    """
    for installation_id, items in groups.items():
        for start in range(0, len(items), limit):
            yield installation_id, items[start : start + limit]


def require_installed_group(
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


def _batch_result(
    data: dict[str, GitHubRepository | None],
    errors: list[GitHubError],
    first_error: Exception | None,
    reason: str | None,
) -> tuple[GitHubResult, int]:
    """Finish one installation batch without losing any usable aliases.

    Returns
    -------
    tuple[GitHubResult, int]
        For example, a refused second group leaves the first group's data
        and a non-zero status.

    A transport failure propagates when no installation returned data.
    """
    if not data and first_error is not None:
        raise first_error
    result = GitHubResult(data=data, errors=errors or None, partial_failure=reason)
    return result, int(reason is not None)


def decode_group_result(body: bytes, *, remaining: int | None) -> GitHubResult:
    """Decode one GraphQL group and keep accessible aliases on quota exhaustion.

    Returns
    -------
    GitHubResult
        Decoded group result, marked ``rate_limited`` when partial quota errors occur.

    Raises
    ------
    GitHubRateLimitError
        If quota is exhausted and the response returned no accessible data.
    """
    decoded = msgspec.json.decode(body, type=GitHubResult)
    if decoded.data and not decoded.errors:
        return decoded
    if not pr_quota_refused(body, has_errors=bool(decoded.errors), remaining=remaining):
        return decoded
    log_rate_limit(retry_after_seconds=None, remaining=remaining)
    if not decoded.data:
        msg = "GitHub installation GraphQL request rate limited."
        raise GitHubRateLimitError(msg, retry_after_seconds=None)
    return msgspec.structs.replace(decoded, partial_failure="rate_limited")


def partial_failure_reason(
    *,
    has_uninstalled: bool,
    group_failure: str | None,
    first_error: Exception | None,
) -> str | None:
    """Choose the bounded partial-failure category for a merged batch.

    Returns
    -------
    str or None
        Rate limits take precedence so even a missing installation cannot
        hide the signal to stop requesting URL batches.
    """
    if group_failure == "rate_limited":
        return group_failure
    if has_uninstalled:
        return "not_installed"
    return group_failure or (
        failure_category(first_error) if first_error is not None else None
    )


def graphql_path(api_base_url: str) -> str:
    """Resolve the GraphQL endpoint relative to ``api_base_url``.

    Returns ``/graphql`` for root bases such as ``https://api.github.com`` and
    an origin-anchored ``https://host/api/graphql`` URL when ``api_base_url``
    carries a REST path prefix such as ``/api/v3``.

    Returns
    -------
    str
        Relative ``/graphql`` path or origin-anchored Enterprise GraphQL URL.
    """
    parsed = urllib.parse.urlsplit(api_base_url)
    if parsed.path.rstrip("/"):
        return urllib.parse.urlunsplit((
            parsed.scheme,
            parsed.netloc,
            "/api/graphql",
            "",
            "",
        ))
    return "/graphql"


async def read_by_installation(
    urls: list[str],
    *,
    resolve_installation_id: cabc.Callable[[str], cabc.Awaitable[int]],
    read_group: GroupReader,
    deadline: BatchDeadline,
) -> tuple[GitHubResult, int]:
    """Merge installation groups until the deadline or a rate limit.

    Returns
    -------
    tuple[GitHubResult, int]
        Available data and ``1`` when an installation failed, else ``0``.
    """
    async with asyncio.timeout(deadline.remaining()):
        groups, has_uninstalled = await group_urls_by_installation(
            urls, resolve_installation_id
        )
    require_installed_group(groups, has_uninstalled=has_uninstalled)
    data: dict[str, GitHubRepository | None] = {}
    errors: list[GitHubError] = []
    first_error: Exception | None = None
    group_failure: str | None = None
    for installation_id, items in installation_batches(groups):
        if deadline.remaining() <= 0:
            message = "GitHub batch deadline exceeded."
            first_error = first_error or TimeoutError(message)
            break
        try:
            async with asyncio.timeout(deadline.remaining()):
                decoded = await read_group(installation_id, items)
        except GitHubRateLimitError as error:
            first_error = error
            group_failure = error.category
            break
        except (
            GitHubAppError,
            TimeoutError,
            ProtocolError,
            msgspec.DecodeError,
        ) as error:
            first_error = first_error or error
            continue
        group_failure = merge_group_result(
            data, errors, decoded, group_failure=group_failure
        )
        if decoded.partial_failure == "rate_limited":
            group_failure = "rate_limited"
            break
    reason = partial_failure_reason(
        has_uninstalled=has_uninstalled,
        group_failure=group_failure,
        first_error=first_error,
    )
    return _batch_result(data, errors, first_error, reason)
