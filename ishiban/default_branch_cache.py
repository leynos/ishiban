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
    """One cached repository default branch and its clock observations."""

    name: str
    expires_at: float
    observed_at: float
    last_used_at: float


class DefaultBranchCache:
    """Bounded LRU and TTL cache for repository default branch names.

    For example, repeated five-minute collector refreshes reuse one cached
    default branch per ``owner/repo`` until its monotonic TTL expires. Reads
    update in-memory recency and prune expired entries; these are bounded,
    process-local bookkeeping effects, not durable writes.
    """

    def __init__(
        self,
        *,
        clock: cabc.Callable[[], float] | None = None,
        wall_clock: cabc.Callable[[], float] | None = None,
        ttl_seconds: float = DEFAULT_BRANCH_TTL_SECONDS,
        capacity: int = MAX_DEFAULT_BRANCH_ENTRIES,
    ) -> None:
        """Bind clocks, an expiry window, and a maximum repository count."""
        self._clock = time.monotonic if clock is None else clock
        self._wall_clock = time.time if wall_clock is None else wall_clock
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
        entry = self._fresh_entry(repository)
        if entry is None:
            return None
        touched = dc.replace(entry, last_used_at=self._wall_clock())
        self._entries[repository.lower()] = touched
        return touched.name

    def _fresh_entry(self, repository: str) -> _DefaultBranchEntry | None:
        """Return the fresh entry for one repository, touching its recency.

        Returns
        -------
        _DefaultBranchEntry or None
            The live entry, or ``None`` when absent or expired.
        """
        return fresh_cache_entry(self._entries, repository.lower(), now=self._clock())

    def remember(self, repository: str, branch_name: str | None) -> None:
        """Store a nonempty default branch name without overwriting with ``None``.

        For example, a partial response lacking ``defaultBranchRef`` leaves an
        earlier verified default branch intact.
        """
        trimmed = (branch_name or "").strip()
        if not trimmed:
            return
        observed_at = self._wall_clock()
        entry = _DefaultBranchEntry(
            name=trimmed,
            expires_at=self._clock() + self._ttl_seconds,
            observed_at=observed_at,
            last_used_at=observed_at,
        )
        remember_cache_entry(
            self._entries, repository.lower(), entry, capacity=self._capacity
        )

    def seed(self, repository: str, fact: tuple[str, float, float]) -> None:
        """Seed an entry from a persisted observation and use time.

        Seeding is not a cache use: it preserves the shared use time and an
        existing entry's local LRU position. A newer local observation wins. A
        newer shared observation replaces it, keeps only its remaining
        lifetime, and retains the later of the local and shared use times.
        """
        branch_name, observed_at, last_used_at = fact
        trimmed = (branch_name or "").strip()
        if not trimmed:
            return
        key = repository.lower()
        existing = self._live_entry(key)
        if existing is not None and existing.observed_at >= observed_at:
            return
        remaining = self._remaining_lifetime(observed_at)
        if remaining <= 0:
            return
        entry = _DefaultBranchEntry(
            name=trimmed,
            expires_at=self._clock() + remaining,
            observed_at=observed_at,
            last_used_at=self._latest_use(existing, last_used_at),
        )
        self._store_seeded(key, entry, existing)

    def _live_entry(self, key: str) -> _DefaultBranchEntry | None:
        """Return one unexpired entry, removing it when expired.

        Returns
        -------
        _DefaultBranchEntry or None
            The live entry, or ``None`` when absent or expired.
        """
        entry = self._entries.get(key)
        if entry is not None and entry.expires_at <= self._clock():
            del self._entries[key]
            return None
        return entry

    def _remaining_lifetime(self, observed_at: float) -> float:
        """Return the remaining TTL from one persisted observation.

        Returns
        -------
        float
            Remaining seconds, possibly zero or negative.
        """
        return self._ttl_seconds - max(0.0, self._wall_clock() - observed_at)

    @staticmethod
    def _latest_use(existing: _DefaultBranchEntry | None, last_used_at: float) -> float:
        """Return the later of the local and shared use times.

        Returns
        -------
        float
            The later use time.
        """
        return (
            max(existing.last_used_at, last_used_at)
            if existing is not None
            else last_used_at
        )

    def _store_seeded(
        self,
        key: str,
        entry: _DefaultBranchEntry,
        existing: _DefaultBranchEntry | None,
    ) -> None:
        """Store a seeded entry without moving an existing entry's LRU position."""
        if existing is None:
            remember_cache_entry(self._entries, key, entry, capacity=self._capacity)
        else:
            self._entries[key] = entry

    def facts(self) -> dict[str, tuple[str, float, float]]:
        """Return fresh branch facts, including observation and use times.

        Returns
        -------
        dict[str, tuple[str, float, float]]
            Branch name, observation epoch and last-use epoch by ``owner/repo``.
        """
        now = self._clock()
        facts: dict[str, tuple[str, float, float]] = {}
        for repository in list(self._entries):
            entry = self._entries.get(repository)
            if entry is None:
                continue
            if entry.expires_at <= now:
                del self._entries[repository]
                continue
            facts[repository] = (
                entry.name,
                entry.observed_at,
                entry.last_used_at,
            )
        return facts

    @property
    def ttl_seconds(self) -> float:
        """The configured expiry window in seconds."""
        return self._ttl_seconds

    @property
    def capacity(self) -> int:
        """The configured maximum repository count."""
        return self._capacity


def resolve_default_branch(
    url: str,
    batch_defaults: cabc.Mapping[str, str],
    default_branches: DefaultBranchCache | None,
    *,
    known_defaults: cabc.Mapping[str, str] | None = None,
) -> str | None:
    """Resolve one PR's repository default branch from batch facts or cache.

    A default reused from the known snapshot records a cache use when the cache
    is available, so lookups update shared recency without extending the TTL.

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
        if default_branches is not None:
            cached = default_branches.get(repo)
            if cached is not None:
                return cached
        return known_defaults[repo]
    return default_branches.get(repo) if default_branches is not None else None
