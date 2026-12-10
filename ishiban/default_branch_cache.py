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
    """One cached repository default branch with monotonic and wall expiries."""

    name: str
    expires_at: float
    observed_at: float


class DefaultBranchCache:
    """Bounded LRU and TTL cache for repository default branch names.

    For example, repeated five-minute collector refreshes reuse one cached
    default branch per ``owner/repo`` until its monotonic TTL expires.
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
        return entry.name if entry is not None else None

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
        entry = _DefaultBranchEntry(
            name=trimmed,
            expires_at=self._clock() + self._ttl_seconds,
            observed_at=self._wall_clock(),
        )
        remember_cache_entry(
            self._entries, repository.lower(), entry, capacity=self._capacity
        )

    def seed(self, repository: str, branch_name: str, observed_at: float) -> None:
        """Seed a fresh entry from a persisted wall-clock observation.

        An existing fresh in-memory entry wins. A persisted fact older than the
        TTL is ignored, and a younger one keeps only its remaining lifetime.
        """
        trimmed = (branch_name or "").strip()
        if not trimmed or self.get(repository) is not None:
            return
        age = max(0.0, self._wall_clock() - observed_at)
        remaining = self._ttl_seconds - age
        if remaining <= 0:
            return
        entry = _DefaultBranchEntry(
            name=trimmed,
            expires_at=self._clock() + remaining,
            observed_at=observed_at,
        )
        remember_cache_entry(
            self._entries, repository.lower(), entry, capacity=self._capacity
        )

    def observed_at(self, repository: str) -> float | None:
        """Return the wall-clock observation time for a fresh cached entry.

        Returns
        -------
        float or None
            Epoch seconds when the entry is fresh, or ``None`` on a miss.
        """
        entry = self._fresh_entry(repository)
        return entry.observed_at if entry is not None else None

    def facts(self) -> dict[str, tuple[str, float]]:
        """Return fresh branch names and their wall-clock observation times.

        Returns
        -------
        dict[str, tuple[str, float]]
            Branch name and observation epoch by ``owner/repo``.
        """
        now = self._clock()
        facts: dict[str, tuple[str, float]] = {}
        for repository in list(self._entries):
            entry = fresh_cache_entry(self._entries, repository, now=now)
            if entry is not None:
                facts[repository] = (entry.name, entry.observed_at)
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
