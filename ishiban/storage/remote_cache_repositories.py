"""Read and reconcile cached access evidence for workspace repositories.

``studio_service`` reads repository rows and statuses. ``studio_github`` reconciles
access and records GraphQL quota, and ``studio_roadmap_reads`` records quota too.
``reconcile_repository_access`` applies one decision per cached repository in a
single transaction on the ``RemoteCacheStore``, so a failure applies none of them.
It exchanges ``RepositoryAccess`` and ``RepositoryRecord`` values from
``ishiban/github_facts.py``, and ADR 0021 keeps this SQL behind the
``ishiban/storage/remote_cache*`` boundary.
"""

import contextlib
import typing as typ

import sqlalchemy as sa

from ishiban.repository_access import RepositoryStatus
from ishiban.github_facts import GraphqlQuota, RepositoryAccess, RepositoryRecord
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST, RemoteCacheStore
from ishiban.storage.remote_cache_issue_queries import (
    FORGET_REFUSED_SYNC,
    forget_repository,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_REPOSITORIES = sa.text(
    "SELECT r.repository, r.access_status, r.is_private, "
    "CASE WHEN m.repository IS NULL THEN NULL "
    "WHEN m.file_path IS NULL THEN 'Unavailable' "
    "ELSE 'Markdown only' END AS fallback, "
    "m.export_json AS roadmap_json, "
    "r.default_branch, i.graphql_remaining, i.graphql_reset_at, "
    "(SELECT count(*) FROM github_issues gi "
    " WHERE gi.github_host = r.github_host "
    "   AND gi.repository = r.repository "
    "   AND gi.state = 'open') AS open_issue_count "
    "FROM workspace_repositories w "
    "JOIN github_repositories r "
    "  ON r.github_host = w.github_host "
    " AND r.repository = w.repository "
    "LEFT JOIN github_app_installations i "
    "  ON i.github_host = r.github_host "
    " AND i.installation_id = r.installation_id "
    "LEFT JOIN roadmap_exports m ON m.github_host = r.github_host "
    " AND m.repository = r.repository "
    # An empty commit marks a retired document, not an absence.
    " AND m.commit_oid <> '' "
    " AND r.access_status = 'accessible' "
    "WHERE w.workspace_id = :ws "
    "ORDER BY r.repository"
)
_LINKED = sa.text(
    "SELECT r.repository, r.access_status, r.is_private "
    "FROM workspace_repositories w "
    "JOIN github_repositories r "
    "  ON r.github_host = w.github_host "
    " AND r.repository = w.repository "
    "WHERE w.workspace_id = :ws ORDER BY r.repository"
)
_CACHED = sa.text(
    "SELECT repository, is_private FROM github_repositories "
    "WHERE github_host = :host ORDER BY repository"
)


async def read_cached_repositories(
    store: RemoteCacheStore, workspace_id: str
) -> list[RepositoryRecord]:
    """Return workspace-linked repositories with access status and open counts.

    Returns
    -------
    list[RepositoryRecord]
        Repository evidence ordered by repository slug.
    """
    async with store.engine.connect() as conn:
        rows = (await conn.execute(_REPOSITORIES, {"ws": workspace_id})).mappings()
        return [
            RepositoryRecord(
                repository=str(row["repository"]),
                access_status=str(row["access_status"]),
                is_private=bool(row["is_private"]),
                default_branch=row["default_branch"],
                open_issue_count=int(row["open_issue_count"]),
                roadmap_json=row["roadmap_json"],
                roadmap_fallback=row["fallback"],
                graphql_remaining=row["graphql_remaining"],
                graphql_reset_at=row["graphql_reset_at"],
            )
            for row in rows
        ]


async def repository_statuses(
    store: RemoteCacheStore, workspace_id: str
) -> dict[str, RepositoryStatus]:
    """Read access statuses without loading any roadmap publications.

    Returns
    -------
    dict[str, RepositoryStatus]
        For example, ``{"leynos/ishiban": "accessible"}``.
    """
    async with store.engine.connect() as conn:
        rows = (await conn.execute(_LINKED, {"ws": workspace_id})).mappings()
        return {str(row["repository"]): RepositoryStatus(row["access_status"]) for row in rows}


async def reconcile_repository_access(
    store: RemoteCacheStore,
    decide: cabc.Callable[[str], RepositoryAccess | None],
    fetched_at: str,
) -> int:
    """Apply one access decision per cached repository in a single transaction.

    This includes repositories without a workspace link. Otherwise one would
    keep its access and its text for a later link.

    A None decision means that GitHub gave no answer, so the last known row
    stays. Losing access to a private repository also deletes its cached text.
    Proven access clears an earlier refusal, so the next read asks GitHub again.

    Returns
    -------
    int
        Number of rows of text deleted.
    """
    purged = 0
    async with contextlib.AsyncExitStack() as purges, store.write() as conn:
        cached = await conn.execute(_CACHED, {"host": DEFAULT_GITHUB_HOST})
        for row in cached.mappings().all():
            repository = str(row["repository"]).lower()
            access = decide(repository)
            if access is None:
                continue
            key = {"host": DEFAULT_GITHUB_HOST, "repo": repository}
            await conn.execute(
                sa.text(
                    "UPDATE github_repositories "
                    "SET installation_id = :iid, access_status = :status, "
                    "fetched_at = :now "
                    "WHERE github_host = :host AND repository = :repo"
                ),
                {
                    **key,
                    "iid": access.installation_id,
                    "status": access.status,
                    "now": fetched_at,
                },
            )
            if access.status == "accessible":
                await conn.execute(FORGET_REFUSED_SYNC, {"repo": repository})
            elif row["is_private"]:
                store.roadmap_access.purging(purges, repository)
                purged += await forget_repository(conn, repository)
    return purged


async def record_graphql_quota(
    store: RemoteCacheStore, repository: str, quota: GraphqlQuota
) -> None:
    """Share remaining points with repositories on the same installation."""
    if quota.remaining is None:
        return
    async with contextlib.AsyncExitStack() as purges, store.write() as conn:
        await conn.execute(
            sa.text(
                "UPDATE github_app_installations SET graphql_remaining=:remaining, "
                "graphql_reset_at=:reset WHERE github_host=:host AND installation_id=("
                "SELECT installation_id FROM github_repositories "
                "WHERE github_host=:host AND repository=:repo)"
            ),
            {
                "remaining": quota.remaining,
                "reset": quota.reset_at,
                "repo": repository,
                "host": DEFAULT_GITHUB_HOST,
            },
        )
