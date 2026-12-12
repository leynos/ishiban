"""Persist the shared repository default-branch cache.

For example, ``read_repository_defaults`` returns unexpired facts and
``write_repository_defaults`` upserts discoveries while pruning old rows.
"""

import typing as typ

import sqlalchemy as sa

from ishiban.default_branch_cache import (
    DEFAULT_BRANCH_TTL_SECONDS,
    MAX_DEFAULT_BRANCH_ENTRIES,
    SharedDefaultBranchFact,
)
from ishiban.storage.models import repository_default_branches

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncEngine


def _wall_time(wall_clock: cabc.Callable[[], float]) -> float:
    """Return the current epoch from the injected clock.

    Returns
    -------
    float
        Current epoch seconds.
    """
    return wall_clock()


async def read_repository_defaults(
    engine: AsyncEngine,
    *,
    wall_clock: cabc.Callable[[], float],
) -> dict[str, SharedDefaultBranchFact]:
    """Return unexpired shared default branches for PR enrichment.

    Rows are ordered from least to most recently used so a cache seeded in
    this order preserves the shared LRU ranking.

    Returns
    -------
    dict[str, SharedDefaultBranchFact]
        Branch facts by ``owner/repo``.
    """
    cutoff = _wall_time(wall_clock) - DEFAULT_BRANCH_TTL_SECONDS
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                sa
                .select(
                    repository_default_branches.c.repository,
                    repository_default_branches.c.branch_name,
                    repository_default_branches.c.observed_at,
                    repository_default_branches.c.last_used_at,
                )
                .where(repository_default_branches.c.observed_at >= cutoff)
                .order_by(
                    repository_default_branches.c.last_used_at.asc(),
                    repository_default_branches.c.observed_at.asc(),
                    repository_default_branches.c.repository.asc(),
                )
            )
        ).all()
    return {
        row.repository: SharedDefaultBranchFact(
            row.branch_name,
            float(row.observed_at),
            float(row.last_used_at),
        )
        for row in rows
    }


async def write_repository_defaults(
    engine: AsyncEngine,
    lock: asyncio.Lock,
    values: cabc.Mapping[str, SharedDefaultBranchFact],
    *,
    wall_clock: cabc.Callable[[], float],
) -> None:
    """Upsert shared default branches and prune expired or excess rows.

    A delayed writer cannot replace a newer observation: the upsert keeps the
    newest observation and the latest use time. Excess rows are pruned by last
    use, so frequent access protects an older observation.
    """
    cutoff = _wall_time(wall_clock) - DEFAULT_BRANCH_TTL_SECONDS
    async with lock, engine.begin() as connection:
        for repository, fact in values.items():
            branch = fact.branch_name
            observed_at = fact.observed_at
            last_used_at = fact.last_used_at
            is_valid = repository and branch and observed_at >= cutoff
            if not is_valid:
                continue
            await connection.execute(
                sa.text(
                    "INSERT INTO repository_default_branches "
                    "(repository, branch_name, observed_at, last_used_at) "
                    "VALUES (:repository, :branch_name, :observed_at, "
                    ":last_used_at) "
                    "ON CONFLICT(repository) DO UPDATE SET "
                    "branch_name=CASE "
                    "WHEN excluded.observed_at > "
                    "repository_default_branches.observed_at "
                    "THEN excluded.branch_name "
                    "ELSE repository_default_branches.branch_name END, "
                    "observed_at=MAX(repository_default_branches.observed_at, "
                    "excluded.observed_at), "
                    "last_used_at=MAX(repository_default_branches.last_used_at, "
                    "excluded.last_used_at)"
                ),
                {
                    "repository": repository,
                    "branch_name": branch,
                    "observed_at": observed_at,
                    "last_used_at": last_used_at,
                },
            )
        await connection.execute(
            sa.text(
                "DELETE FROM repository_default_branches WHERE observed_at < :cutoff"
            ),
            {"cutoff": cutoff},
        )
        await connection.execute(
            sa.text(
                "DELETE FROM repository_default_branches WHERE repository NOT IN "
                "(SELECT repository FROM repository_default_branches "
                "ORDER BY last_used_at DESC, observed_at DESC, repository ASC "
                "LIMIT :capacity)"
            ),
            {"capacity": MAX_DEFAULT_BRANCH_ENTRIES},
        )
