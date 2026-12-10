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
    from ishiban.domain import PullRequest
    from ishiban.storage import Store


async def seed_shared_defaults(store: Store, cache: DefaultBranchCache) -> None:
    """Seed the in-memory cache from facts shared by another process."""
    read_defaults = getattr(store, "repository_defaults", None)
    if read_defaults is None:
        return
    try:
        persisted = await read_defaults()
    except OperationalError:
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
        logger.warning("Catalogue storage unavailable; shared defaults not saved.")


def repository_default(cache: DefaultBranchCache, prs: list[PullRequest]) -> str | None:
    """Return a fresh default for the first known repository in ``prs``.

    Returns
    -------
    str or None
        The repository default branch when the shared cache knows one.
    """
    for pr in prs:
        repository = pr_repository(pr.url)
        if repository is None:
            continue
        branch = cache.get(repository)
        if branch is not None:
            return branch
    return None
