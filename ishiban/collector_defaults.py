"""Synchronize the collector's shared repository default-branch cache.

For example, ``seed_shared_defaults`` imports facts written by the inspector,
and ``persist_shared_defaults`` publishes collector discoveries back to it.
"""

import typing as typ

from sqlalchemy.exc import OperationalError

from ishiban.pr_identity import pr_repository

if typ.TYPE_CHECKING:
    import logging

    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.storage import Store


async def seed_shared_defaults(
    store: Store, cache: DefaultBranchCache, *, logger: logging.Logger
) -> None:
    """Seed the in-memory cache from facts shared by another process."""
    read_defaults = getattr(store, "repository_defaults", None)
    if read_defaults is None:
        return
    try:
        persisted = await read_defaults()
    except OperationalError:
        logger.warning("Shared default branches unavailable category=storage")
        return
    for repository, (branch, observed_at) in persisted.items():
        cache.seed(repository, branch, observed_at)


async def persist_shared_defaults(
    store: Store, cache: DefaultBranchCache, *, logger: logging.Logger
) -> None:
    """Publish this collector's fresh defaults for the inspector process."""
    remember_defaults = getattr(store, "remember_repository_defaults", None)
    if remember_defaults is None:
        return
    try:
        await remember_defaults(cache.facts())
    except OperationalError:
        logger.warning("Shared default branches not saved category=storage")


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
