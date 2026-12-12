"""Bounded selected-repository pagination for Studio installation sync."""

import json
import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.github_app_auth import InstallationInfo
    from ishiban.github_app_transport import GitHubAppTransport

MAX_SELECTED_REPO_PAGES = 20
PAGE_SIZE = 100


def _repository_names(payload: object) -> tuple[set[str], int]:
    """Return normalized names and the page length from one REST payload.

    Returns
    -------
    tuple[set[str], int]
        Accepted repository names and the raw item count for pagination.
    """
    items = payload.get("repositories") if isinstance(payload, dict) else []
    if not isinstance(items, list):
        return set(), 0
    names = {
        str(name).lower()
        for entry in items
        if isinstance(entry, dict) and (name := entry.get("full_name"))
    }
    return names, len(items)


async def _selected_names(
    transport: GitHubAppTransport, account_login: str
) -> set[str]:
    """Read at most twenty selected-repository pages for one installation.

    Returns
    -------
    set[str]
        Normalized repository names within the page bound.
    """
    names: set[str] = set()
    for page in range(1, MAX_SELECTED_REPO_PAGES + 1):
        response = await transport.get_rest(
            account_login, f"/installation/repositories?per_page=100&page={page}"
        )
        page_names, item_count = _repository_names(json.loads(response.body))
        names.update(page_names)
        if item_count < PAGE_SIZE:
            break
    return names


async def fetch_selected_repositories(
    transport: GitHubAppTransport, installations: tuple[InstallationInfo, ...]
) -> dict[int, set[str]]:
    """Fetch normalized repository sets only for active selected installations.

    Returns
    -------
    dict[int, set[str]]
        Repository names indexed by installation ID.
    """
    selected: dict[int, set[str]] = {}
    for info in installations:
        if info.is_suspended or info.repository_selection != "selected":
            continue
        selected[info.installation_id] = await _selected_names(
            transport, info.account_login
        )
    return selected
