"""Bounded selected-repository pagination for Studio installation sync."""

import json
import typing as typ

from ishiban.github_app_config import GitHubAppError, GitHubRateLimitError
from ishiban.github_facts import RepositoryAccess
from ishiban.observation import ProtocolError

if typ.TYPE_CHECKING:
    from ishiban.github_app_auth import InstallationInfo
    from ishiban.github_app_transport import GitHubAppTransport

MAX_SELECTED_REPO_PAGES = 20
PAGE_SIZE = 100
_SELECTION_ERRORS = (
    GitHubAppError,
    TimeoutError,
    ValueError,
    ProtocolError,
    OSError,
)


def _repository_name(entry: object) -> str:
    """Return one normalized name, for example ``leynos/ishiban``.

    Returns
    -------
    str
        The lowercase ``full_name``.

    Raises
    ------
    ProtocolError
        If the entry omits a valid ``full_name``.
    """
    if not isinstance(entry, dict):
        message = "Malformed installation repository entry."
        raise ProtocolError(message)
    name = entry.get("full_name")
    if not isinstance(name, str) or not name.strip():
        message = "Installation repository entry omits full_name."
        raise ProtocolError(message)
    return name.lower()


def _repository_names(payload: object) -> tuple[set[str], int]:
    """Return normalized names and the page length from one REST payload.

    Returns
    -------
    tuple[set[str], int]
        Accepted repository names and the raw item count for pagination.

    Raises
    ------
    ProtocolError
        If the envelope holds no repository list.
    """
    items = payload.get("repositories") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        message = "Malformed installation repositories envelope."
        raise ProtocolError(message)
    return {_repository_name(entry) for entry in items}, len(items)


async def _selected_names(
    transport: GitHubAppTransport, account_login: str
) -> set[str]:
    """Read at most twenty selected-repository pages for one installation.

    Returns
    -------
    set[str]
        Normalized repository names within the page bound.

    Raises
    ------
    ProtocolError
        If the final page is full, because the inventory is then incomplete.
    """
    names: set[str] = set()
    for page in range(1, MAX_SELECTED_REPO_PAGES + 1):
        response = await transport.get_rest(
            account_login, f"/installation/repositories?per_page=100&page={page}"
        )
        page_names, item_count = _repository_names(json.loads(response.body))
        names.update(page_names)
        if item_count < PAGE_SIZE:
            return names
    message = "Installation repository inventory exceeds its page bound."
    raise ProtocolError(message)


class SelectionInventory(typ.NamedTuple):
    """Per-installation selected-repository sets plus failed/incomplete IDs.

    ``retry_after_seconds`` is the longest delay that a rate limit asked for.
    """

    selected: dict[int, set[str]]
    failed: set[int]
    retry_after_seconds: int | None = None

    def unread_owners(
        self, installations: tuple[InstallationInfo, ...]
    ) -> frozenset[str]:
        """Name the accounts whose repositories this inventory cannot vouch for.

        Returns
        -------
        frozenset[str]
            Lowercase logins, for example ``{"leynos"}``.
        """
        return frozenset(
            info.account_login.lower()
            for info in installations
            if info.installation_id in self.failed
        )

    def access(
        self, repository: str, info: InstallationInfo | None
    ) -> RepositoryAccess | None:
        """Decide access, or decline when this installation's listing failed.

        Returns
        -------
        RepositoryAccess or None
            None without an answer from GitHub, so the last known row stays.
        """
        if info is not None and info.installation_id in self.failed:
            return None
        return _classify(repository, info, self.selected)


def _has_selection(info: InstallationInfo) -> bool:
    """Tell whether an active installation limits its repositories to a list.

    Returns
    -------
    bool
        False for a suspended installation or one that covers every repository.
    """
    return not info.is_suspended and info.repository_selection == "selected"


async def fetch_selected_repositories(
    transport: GitHubAppTransport, installations: tuple[InstallationInfo, ...]
) -> SelectionInventory:
    """Fetch normalized repository sets for active selected installations.

    Isolates per-installation failures and incomplete inventories so healthy
    installations can still reconcile while failed members stay stale.

    Returns
    -------
    SelectionInventory
        Normalized sets for healthy installations and IDs for failed ones.
    """
    selected: dict[int, set[str]] = {}
    failed: set[int] = set()
    delays: list[int] = []
    for info in installations:
        if not _has_selection(info):
            continue
        try:
            selected[info.installation_id] = await _selected_names(
                transport, info.account_login
            )
        except _SELECTION_ERRORS as error:
            failed.add(info.installation_id)
            if isinstance(error, GitHubRateLimitError):
                delays.append(error.retry_after_seconds or 0)
    return SelectionInventory(selected, failed, max(delays, default=None))


def _classify(
    repository: str,
    info: InstallationInfo | None,
    selected_repos: dict[int, set[str]],
) -> RepositoryAccess:
    """Decide installation and access status for one workspace repository.

    Returns
    -------
    RepositoryAccess
        Installation ID (if linked) and normalized access status token.
    """
    if info is None:
        return RepositoryAccess(None, "not_installed")
    if info.is_suspended:
        return RepositoryAccess(info.installation_id, "suspended")
    if info.repository_selection == "selected":
        allowed = selected_repos.get(info.installation_id, set())
        if repository not in allowed:
            return RepositoryAccess(None, "not_installed")
    return RepositoryAccess(info.installation_id, "accessible")
