"""Bounded LRU and TTL cache for repository default branch names.

For example, repeated five-minute collector refreshes reuse one cached default
branch per ``owner/repo`` until its monotonic TTL expires, avoiding redundant
GitHub ``defaultBranchRef`` queries.
"""

import collections
import dataclasses as dc
import time
import typing as typ

from ishiban.cache_entries import remember_cache_entry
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
        """Return a fresh cached default without recording a use.

        An expired entry is removed. Cache writes belong to the caller's
        command step, so a lookup does not populate this cache.

        Returns
        -------
        str or None
            The cached branch name if still fresh, or ``None`` on a miss.
        """
        entry = self._live_entry(repository.lower())
        return entry.name if entry is not None else None

    def use(self, repository: str) -> str | None:
        """Return a fresh default and record its use.

        A use moves the entry to the most-recently-used position and updates
        its wall-clock use time without changing the observation or its TTL.

        Returns
        -------
        str or None
            The cached branch name if still fresh, or ``None`` on a miss.
        """
        key = repository.lower()
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.expires_at <= self._clock():
            del self._entries[key]
            return None
        touched = dc.replace(entry, last_used_at=self._wall_clock())
        self._entries[key] = touched
        self._entries.move_to_end(key)
        return touched.name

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
        existing entry's local LRU position. A newer local observation wins,
        but a later shared use still advances that entry's recency without
        extending its TTL. A newer shared observation replaces it, keeps only
        its remaining lifetime, and retains the later use time.
        """
        branch_name, observed_at, last_used_at = fact
        trimmed = (branch_name or "").strip()
        if not trimmed:
            return
        key = repository.lower()
        existing = self._live_entry(key)
        if existing is not None and existing.observed_at >= observed_at:
            if last_used_at > existing.last_used_at:
                merged = dc.replace(existing, last_used_at=last_used_at)
                self._store_seeded(key, merged)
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
        self._store_seeded(key, entry)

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

    def _store_seeded(self, key: str, entry: _DefaultBranchEntry) -> None:
        """Store a seeded entry in merged last-use order.

        Local entries and shared facts are merged by their wall-clock use
        times, so a shared entry cannot appear more recent than a local use.
        Seeding does not change any observation or TTL.
        """
        self._entries.pop(key, None)
        items = list(self._entries.items())
        items.append((key, entry))
        items.sort(key=lambda item: item[1].last_used_at)
        self._entries.clear()
        self._entries.update(items)
        while len(self._entries) > self._capacity:
            self._entries.popitem(last=False)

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
    """Resolve one PR's repository default branch from fresh facts or cache.

    ``batch_defaults`` and ``known_defaults`` contain defaults observed during
    this lookup and are always trusted. The cache fallback is read-only and
    never returns an entry that has expired since the query was built.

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
