"""Merge bounded GitHub App installation groups without losing valid siblings."""

import typing as typ

from ishiban.github_app_config import GitHubNotInstalledError
from ishiban.github_query import pr_owner

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_http import GitHubError, GitHubRepository, GitHubResult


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
) -> None:
    """Accumulate available data and error markers from one installation."""
    data.update(decoded.data or {})
    errors.extend(decoded.errors or [])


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
