"""Bounded LRU and TTL cache for repository default branch names.

For example, repeated five-minute collector refreshes reuse one cached default
branch per ``owner/repo`` until its monotonic TTL expires, avoiding redundant
GitHub ``defaultBranchRef`` queries.
"""

import collections
import dataclasses as dc
import time
import typing as typ

from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry
from ishiban.pr_identity import pr_repository

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_DEFAULT_BRANCH_ENTRIES = 256
DEFAULT_BRANCH_TTL_SECONDS = 3600.0


@dc.dataclass(frozen=True, slots=True)
class _DefaultBranchEntry:
    """One cached repository default branch with a monotonic expiry."""

    name: str
    expires_at: float


class DefaultBranchCache:
    """Bounded LRU and TTL cache for repository default branch names.

    For example, repeated five-minute collector refreshes reuse one cached
    default branch per ``owner/repo`` until its monotonic TTL expires.
    """

    def __init__(
        self,
        *,
        clock: cabc.Callable[[], float] | None = None,
        ttl_seconds: float = DEFAULT_BRANCH_TTL_SECONDS,
        capacity: int = MAX_DEFAULT_BRANCH_ENTRIES,
    ) -> None:
        """Bind a monotonic clock, expiry window, and maximum repository count."""
        self._clock = time.monotonic if clock is None else clock
        self._ttl_seconds = ttl_seconds
        self._capacity = capacity
        self._entries: collections.OrderedDict[str, _DefaultBranchEntry] = (
            collections.OrderedDict()
        )

    def get(self, repository: str) -> str | None:
        """Return a fresh cached default branch name for one ``owner/repo``.

        A hit counts as a use and moves the entry to the most-recently-used
        position; an expired entry is removed. Cache writes belong to the
        caller's command step, so a lookup does not populate this cache.

        Returns
        -------
        str or None
            The cached branch name if still fresh, or ``None`` on a miss.
        """
        entry = fresh_cache_entry(self._entries, repository.lower(), now=self._clock())
        return entry.name if entry is not None else None

    def remember(self, repository: str, branch_name: str | None) -> None:
        """Store a nonempty default branch name without overwriting with ``None``.

        For example, a partial response lacking ``defaultBranchRef`` leaves an
        earlier verified default branch intact.
        """
        trimmed = (branch_name or "").strip()
        if not trimmed:
            return
        entry = _DefaultBranchEntry(
            name=trimmed, expires_at=self._clock() + self._ttl_seconds
        )
        remember_cache_entry(
            self._entries, repository.lower(), entry, capacity=self._capacity
        )


def resolve_default_branch(
    url: str,
    batch_defaults: cabc.Mapping[str, str],
    default_branches: DefaultBranchCache | None,
    *,
    known_defaults: cabc.Mapping[str, str] | None = None,
) -> str | None:
    """Resolve one PR's repository default branch from batch facts or cache.

    Returns
    -------
    str or None
        The known repository default branch, or ``None`` if uncached.
    """
    repo = pr_repository(url)
    if repo is None:
        return None
    if repo in batch_defaults:
        return batch_defaults[repo]
    if known_defaults is not None and known_defaults.get(repo):
        return known_defaults[repo]
    return default_branches.get(repo) if default_branches is not None else None
