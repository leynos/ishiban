"""Persist the shared repository default-branch cache.

For example, ``read_repository_defaults`` returns unexpired facts and
``write_repository_defaults`` upserts discoveries while pruning old rows.
"""

import time
import typing as typ

import sqlalchemy as sa

from ishiban.default_branch_cache import (
    DEFAULT_BRANCH_TTL_SECONDS,
    MAX_DEFAULT_BRANCH_ENTRIES,
)
from ishiban.storage.models import repository_default_branches

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncEngine


async def read_repository_defaults(
    engine: AsyncEngine,
) -> dict[str, tuple[str, float]]:
    """Return unexpired shared default branches for PR enrichment.

    Returns
    -------
    dict[str, tuple[str, float]]
        Branch name and wall-clock observation time by ``owner/repo``.
    """
    cutoff = time.time() - DEFAULT_BRANCH_TTL_SECONDS
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                sa.select(
                    repository_default_branches.c.repository,
                    repository_default_branches.c.branch_name,
                    repository_default_branches.c.observed_at,
                ).where(repository_default_branches.c.observed_at >= cutoff)
            )
        ).all()
    return {row.repository: (row.branch_name, float(row.observed_at)) for row in rows}


async def write_repository_defaults(
    engine: AsyncEngine,
    lock: asyncio.Lock,
    values: cabc.Mapping[str, tuple[str, float]],
) -> None:
    """Upsert shared default branches and prune expired or excess rows."""
    cutoff = time.time() - DEFAULT_BRANCH_TTL_SECONDS
    async with lock, engine.begin() as connection:
        for repository, (branch, observed_at) in values.items():
            is_valid = repository and branch and observed_at >= cutoff
            if not is_valid:
                continue
            await connection.execute(
                sa.text(
                    "INSERT INTO repository_default_branches "
                    "(repository, branch_name, observed_at) "
                    "VALUES (:repository, :branch_name, :observed_at) "
                    "ON CONFLICT(repository) DO UPDATE SET "
                    "branch_name=excluded.branch_name, "
                    "observed_at=excluded.observed_at"
                ),
                {
                    "repository": repository,
                    "branch_name": branch,
                    "observed_at": observed_at,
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
                "ORDER BY observed_at DESC LIMIT :capacity)"
            ),
            {"capacity": MAX_DEFAULT_BRANCH_ENTRIES},
        )
