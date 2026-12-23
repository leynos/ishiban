"""Partition PR batches by GitHub App installation and merge their results.

``GitHubAppTransport.read_pr_batch`` in ``ishiban.github_app_transport`` is the
only production caller. It groups indexed PR URLs with
``group_urls_by_installation``, requests the chunks ``installation_batches``
yields, then combines them with ``merge_group_result``. Aliases keep their
original index throughout, so one failed installation cannot lose or misplace
its siblings' facts. For example, ``graphql_path("https://api.github.com")``
returns ``"/graphql"``.

These helpers perform no network I/O themselves; the caller supplies the
installation resolver.
"""

import typing as typ
import urllib.parse

import msgspec

from ishiban.github_app_config import GitHubNotInstalledError, GitHubRateLimitError
from ishiban.github_app_diagnostics import failure_category
from ishiban.github_app_http import GitHubResult
from ishiban.github_query import pr_owner

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_http import GitHubError, GitHubRepository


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


def raise_if_no_accessible_data(
    data: dict[str, GitHubRepository | None], first_error: Exception | None
) -> None:
    """Preserve the first group failure when no group supplied PR data."""
    if not data and first_error is not None:
        raise first_error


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
    if not (decoded.errors and remaining == 0):
        return decoded
    if not decoded.data:
        msg = "GitHub installation GraphQL quota exhausted."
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
        ``"not_installed"``, a group partial reason, the first error's
        category, or ``None`` when every group succeeded completely.
    """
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
