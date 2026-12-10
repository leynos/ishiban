"""Synchronize the collector's shared repository default-branch cache.

For example, ``seed_shared_defaults`` imports facts persisted by the collector
in another run, and ``persist_shared_defaults`` publishes this collector's
discoveries for the inspector to seed from.
"""

import typing as typ

from sqlalchemy.exc import OperationalError

from ishiban.pr_identity import pr_repository

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import logging

    from ishiban.default_branch_cache import DefaultBranchCache


class SharedDefaultsStore(typ.Protocol):
    """Expose the shared default-branch reads and writes used here."""

    async def repository_defaults(self) -> dict[str, tuple[str, float, float]]:
        """Return unexpired shared default branches."""
        ...

    async def remember_repository_defaults(
        self, values: dict[str, tuple[str, float, float]]
    ) -> None:
        """Persist fresh branch facts and prune stale rows."""
        ...


async def seed_shared_defaults(
    store: SharedDefaultsStore,
    cache: DefaultBranchCache,
    *,
    logger: logging.Logger,
) -> None:
    """Seed the in-memory cache from facts persisted by the collector."""
    try:
        persisted = await store.repository_defaults()
    except OperationalError:
        logger.warning("Shared default branches unavailable category=storage")
        return
    for repository, fact in persisted.items():
        cache.seed(repository, fact)


async def persist_shared_defaults(
    store: SharedDefaultsStore,
    cache: DefaultBranchCache,
    *,
    logger: logging.Logger,
) -> None:
    """Publish this collector's fresh defaults for the inspector process."""
    try:
        await store.remember_repository_defaults(cache.facts())
    except OperationalError:
        logger.warning("Shared default branches not saved category=storage")


def record_default_uses(
    cache: DefaultBranchCache,
    urls: cabc.Iterable[str],
) -> dict[str, str | None]:
    """Record one cache use per PR URL and return each resolved default.

    This explicit command step keeps recency changes out of the catalogue
    builders. A URL without a known repository maps to ``None``.

    Returns
    -------
    dict of str to str or None
        Repository default branch by PR URL, when one is cached.
    """
    defaults: dict[str, str | None] = {}
    for url in urls:
        repository = pr_repository(url)
        defaults[url] = cache.use(repository) if repository is not None else None
    return defaults


def resolved_defaults(
    cache: DefaultBranchCache,
    urls: cabc.Iterable[str],
) -> dict[str, str | None]:
    """Return each URL's fresh default without recording another use.

    Returns
    -------
    dict of str to str or None
        Repository default branch by PR URL, when one is cached.
    """
    return {url: repository_default(cache, url) for url in urls}


def repository_default(cache: DefaultBranchCache, url: str | None) -> str | None:
    """Return the fresh default branch for one primary PR's repository.

    Returns
    -------
    str or None
        The repository default branch when the shared cache knows one.
    """
    repository = pr_repository(url) if url is not None else None
    if repository is None:
        return None
    return cache.get(repository)
