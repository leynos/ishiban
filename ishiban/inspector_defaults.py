"""Purpose-shaped process-local default-branch memo for the inspector."""

import typing as typ

from ishiban.default_branch_cache import DefaultBranchCache, SharedDefaultBranchFact

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class InspectorDefaults:
    """Own the inspector's bounded process-local default-branch memo."""

    def __init__(
        self,
        *,
        clock: cabc.Callable[[], float] | None = None,
        cache: DefaultBranchCache | None = None,
    ) -> None:
        """Bind an optional clock and cache to one inspector memo."""
        self._cache = DefaultBranchCache(clock=clock) if cache is None else cache

    @property
    def cache(self) -> DefaultBranchCache:
        """The bounded cache consulted by the lookup adapter."""
        return self._cache

    @property
    def ttl_seconds(self) -> float:
        """The configured expiry window in seconds."""
        return self._cache.ttl_seconds

    def seed(self, repository: str, fact: SharedDefaultBranchFact) -> None:
        """Seed one shared fact without overwriting a newer local observation."""
        self._cache.seed(repository.strip(), fact)

    def record_use(self, repository: str) -> None:
        """Record one process-local use of a fresh default."""
        self._cache.record_use(repository.strip())

    def remember(self, repository: str, branch: str | None) -> None:
        """Remember one lookup-discovered default."""
        trimmed = (branch or "").strip()
        if trimmed:
            self._cache.remember(repository.strip(), trimmed)

    def get(self, repository: str) -> str | None:
        """Return a fresh default without recording a use.

        Returns
        -------
        str or None
            The fresh cached branch, or ``None`` on a miss or expiry.
        """
        return self._cache.get(repository.strip())
