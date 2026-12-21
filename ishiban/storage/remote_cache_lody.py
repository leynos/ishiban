"""Lody workspace catalogue storage queries over :class:`RemoteCacheStore`.

Atomic workspace-slice replacement keeps cached machines, agent configs, roles,
projects, MCP servers, and linked repositories consistent without duplicating
session projections from ``observatory.sqlite3``.
"""

import json
import typing as typ

import sqlalchemy as sa

from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST, RemoteCacheStore
from ishiban.storage.remote_cache_lody_readers import (
    read_cached_lody_catalogues as read_cached_lody_catalogues,
)
from ishiban.studio_lody_rows import CachedMachineRow

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban import studio_lody_decoders

MAX_LODY_CATALOGUE_ROWS = 500
MAX_WORKSPACE_REPOSITORIES = 2_000


async def _insert_bounded_rows[T](
    conn: AsyncConnection,
    sql: sa.TextClause,
    rows: cabc.Sequence[T],
    values: cabc.Callable[[T], dict[str, object]],
) -> None:
    """Apply a catalogue's row projection inside its existing transaction.

    Raises
    ------
    ValueError
        If ``rows`` exceeds ``MAX_LODY_CATALOGUE_ROWS``.
    """
    if len(rows) > MAX_LODY_CATALOGUE_ROWS:
        message = f"Lody catalogue exceeds {MAX_LODY_CATALOGUE_ROWS} row cache limit."
        raise ValueError(message)
    for item in rows:
        await conn.execute(sql, values(item))


async def replace_workspace_repositories(
    store: RemoteCacheStore,
    workspace_id: str,
    repositories: cabc.Sequence[studio_lody_decoders.CachedWorkspaceRepoLink],
    fetched_at: str,
) -> None:
    """Replace linked repositories for ``workspace_id`` atomically.

    Raises
    ------
    ValueError
        If ``repositories`` exceeds ``MAX_WORKSPACE_REPOSITORIES``.
    """
    if len(repositories) > MAX_WORKSPACE_REPOSITORIES:
        message = (
            f"Workspace repository links exceed {MAX_WORKSPACE_REPOSITORIES} "
            "row cache limit."
        )
        raise ValueError(message)
    async with store.engine.begin() as conn:
        await conn.execute(
            sa.text("DELETE FROM workspace_repositories WHERE workspace_id = :ws"),
            {"ws": workspace_id},
        )
        for item in repositories:
            repo_key = item.full_name.lower()
            await conn.execute(
                sa.text(
                    "INSERT INTO github_repositories ("
                    "github_host, repository, github_repo_id, access_status, "
                    "is_private, fetched_at, last_accessed_at"
                    ") VALUES (:host, :repo, :rid, 'unknown', :priv, :ts, :ts) "
                    "ON CONFLICT(github_host, repository) DO UPDATE SET "
                    "github_repo_id = COALESCE(excluded.github_repo_id, "
                    "github_repo_id), "
                    "is_private = excluded.is_private, "
                    "last_accessed_at = excluded.last_accessed_at"
                ),
                {
                    "host": DEFAULT_GITHUB_HOST,
                    "repo": repo_key,
                    "rid": item.github_repo_id,
                    "priv": 1 if item.is_private else 0,
                    "ts": fetched_at,
                },
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO workspace_repositories "
                    "(workspace_id, github_host, repository, linked_at) "
                    "VALUES (:ws, :host, :repo, :ts)"
                ),
                {
                    "ws": workspace_id,
                    "host": DEFAULT_GITHUB_HOST,
                    "repo": repo_key,
                    "ts": fetched_at,
                },
            )


async def replace_lody_catalogues(
    store: RemoteCacheStore,
    workspace_id: str,
    batch: studio_lody_decoders.LodyCatalogueBatch,
    fetched_at: str,
) -> None:
    """Replace all five Lody dispatch catalogue tables for ``workspace_id``."""
    async with store.engine.begin() as conn:
        for statement in (
            "DELETE FROM lody_machines WHERE workspace_id = :ws",
            "DELETE FROM lody_agent_configs WHERE workspace_id = :ws",
            "DELETE FROM lody_agent_roles WHERE workspace_id = :ws",
            "DELETE FROM lody_projects WHERE workspace_id = :ws",
            "DELETE FROM lody_mcp_servers WHERE workspace_id = :ws",
        ):
            await conn.execute(
                sa.text(statement),
                {"ws": workspace_id},
            )
        await _insert_bounded_rows(
            conn,
            _MACHINE_INSERT,
            batch.machines,
            lambda item: _machine_values(item, workspace_id, fetched_at),
        )
        await _insert_bounded_rows(
            conn,
            _CONFIG_INSERT,
            batch.agent_configs,
            lambda item: _config_values(item, workspace_id, fetched_at),
        )
        await _insert_roles(conn, workspace_id, batch.agent_roles, fetched_at)
        await _insert_projects(conn, workspace_id, batch.projects, fetched_at)
        await _insert_mcp_servers(conn, workspace_id, batch.mcp_servers, fetched_at)


_MACHINE_INSERT = sa.text(
    "INSERT INTO lody_machines ("
    "workspace_id, machine_id, name, online_status, can_use, "
    "availability_json, capabilities_json, quota_json, fetched_at"
    ") VALUES (:ws, :id, :name, :online, :can_use, :avail, :caps, :quota, :ts)"
)
_CONFIG_INSERT = sa.text(
    "INSERT INTO lody_agent_configs ("
    "workspace_id, agent_config_id, name, machine_id, cli_type, agent_type, "
    "run_config_json, availability_json, capability_status, fetched_at"
    ") VALUES (:ws, :id, :name, :mid, :cli, :atype, :rc, :avail, :cap, :ts)"
)


def _base_catalogue_values(
    item: CachedMachineRow | studio_lody_decoders.CachedAgentConfigRow,
    workspace_id: str,
    fetched_at: str,
) -> dict[str, object]:
    """Share the scoped identity parameters of machine and config cache rows.

    Returns
    -------
    dict[str, object]
        Workspace, record, name, and fetch-time SQL parameters.
    """
    record_id = (
        item.machine_id if isinstance(item, CachedMachineRow) else item.agent_config_id
    )
    return {"ws": workspace_id, "id": record_id, "name": item.name, "ts": fetched_at}


def _machine_values(
    item: CachedMachineRow, workspace_id: str, fetched_at: str
) -> dict[str, object]:
    """Project one validated machine onto its cached SQL parameters.

    Returns
    -------
    dict[str, object]
        Named parameters for the machine insert.
    """
    return _base_catalogue_values(item, workspace_id, fetched_at) | {
        "online": item.online_status,
        "can_use": 1 if item.can_use else 0,
        "avail": json.dumps(item.availability),
        "caps": json.dumps(item.capabilities),
        "quota": json.dumps(item.quota),
    }


def _config_values(
    item: studio_lody_decoders.CachedAgentConfigRow, workspace_id: str, fetched_at: str
) -> dict[str, object]:
    """Project one validated agent config onto its cached SQL parameters.

    Returns
    -------
    dict[str, object]
        Named parameters for the agent configuration insert.
    """
    return _base_catalogue_values(item, workspace_id, fetched_at) | {
        "mid": item.machine_id,
        "cli": item.cli_type,
        "atype": item.agent_type,
        "rc": json.dumps(item.run_config),
        "avail": json.dumps(item.availability),
        "cap": item.capability_status,
    }


async def _insert_roles(
    conn: AsyncConnection,
    workspace_id: str,
    rows: cabc.Sequence[studio_lody_decoders.CachedAgentRoleRow],
    fetched_at: str,
) -> None:
    """Insert bounded agent-role rows inside an open transaction."""
    sql = sa.text(
        "INSERT INTO lody_agent_roles ("
        "workspace_id, role_id, name, description, machine_id, machine_count, "
        "agent_config_id, visibility, revision, run_config_json, availability_json, "
        "fetched_at"
        ") VALUES (:ws, :id, :name, :desc, "
        ":mid, :mc, :cid, :vis, :rev, :rc, :avail, :ts)"
    )
    for item in rows[:MAX_LODY_CATALOGUE_ROWS]:
        await conn.execute(
            sql,
            {
                "ws": workspace_id,
                "id": item.role_id,
                "name": item.name,
                "desc": item.description,
                "mid": item.machine_id,
                "mc": item.machine_count,
                "cid": item.agent_config_id,
                "vis": item.visibility,
                "rev": item.revision,
                "rc": json.dumps(item.run_config),
                "avail": json.dumps(item.availability),
                "ts": fetched_at,
            },
        )


async def _insert_projects(
    conn: AsyncConnection,
    workspace_id: str,
    rows: cabc.Sequence[studio_lody_decoders.CachedProjectRow],
    fetched_at: str,
) -> None:
    """Insert bounded project rows inside an open transaction."""
    sql = sa.text(
        "INSERT INTO lody_projects ("
        "workspace_id, project_id, name, kind, repo_full_name, machine_id, "
        "local_path, fetched_at"
        ") VALUES (:ws, :id, :name, :kind, :repo, :mid, :path, :ts)"
    )
    for item in rows[:MAX_LODY_CATALOGUE_ROWS]:
        await conn.execute(
            sql,
            {
                "ws": workspace_id,
                "id": item.project_id,
                "name": item.name,
                "kind": item.kind,
                "repo": None
                if item.repo_full_name is None
                else item.repo_full_name.lower(),
                "mid": item.machine_id,
                "path": item.local_path,
                "ts": fetched_at,
            },
        )


async def _insert_mcp_servers(
    conn: AsyncConnection,
    workspace_id: str,
    rows: cabc.Sequence[studio_lody_decoders.CachedMcpServerRow],
    fetched_at: str,
) -> None:
    """Insert bounded MCP server rows inside an open transaction."""
    sql = sa.text(
        "INSERT INTO lody_mcp_servers ("
        "workspace_id, server_id, name, metadata_json, fetched_at"
        ") VALUES (:ws, :id, :name, :meta, :ts)"
    )
    for item in rows[:MAX_LODY_CATALOGUE_ROWS]:
        await conn.execute(
            sql,
            {
                "ws": workspace_id,
                "id": item.server_id,
                "name": item.name,
                "meta": json.dumps(item.metadata),
                "ts": fetched_at,
            },
        )
