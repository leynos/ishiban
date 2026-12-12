"""Lody workspace catalogue storage queries over :class:`RemoteCacheStore`.

Atomic workspace-slice replacement keeps cached machines, agent configs, roles,
projects, MCP servers, and linked repositories consistent without duplicating
session projections from ``observatory.sqlite3``.
"""

import json
import typing as typ

import sqlalchemy as sa

from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST, RemoteCacheStore

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.studio_lody_decoders import (
        CachedAgentConfigRow,
        CachedAgentRoleRow,
        CachedMachineRow,
        CachedMcpServerRow,
        CachedProjectRow,
        CachedWorkspaceRepoLink,
        LodyCatalogueBatch,
    )

MAX_LODY_CATALOGUE_ROWS = 500
MAX_WORKSPACE_REPOSITORIES = 2_000


async def replace_workspace_repositories(
    store: RemoteCacheStore,
    workspace_id: str,
    repositories: cabc.Sequence[CachedWorkspaceRepoLink],
    fetched_at: str,
) -> None:
    """Replace linked repositories for ``workspace_id`` atomically."""
    async with store.engine.begin() as conn:
        await conn.execute(
            sa.text("DELETE FROM workspace_repositories WHERE workspace_id = :ws"),
            {"ws": workspace_id},
        )
        for item in repositories[:MAX_WORKSPACE_REPOSITORIES]:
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
    batch: LodyCatalogueBatch,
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
        await _insert_machines(conn, workspace_id, batch.machines, fetched_at)
        await _insert_configs(conn, workspace_id, batch.agent_configs, fetched_at)
        await _insert_roles(conn, workspace_id, batch.agent_roles, fetched_at)
        await _insert_projects(conn, workspace_id, batch.projects, fetched_at)
        await _insert_mcp_servers(conn, workspace_id, batch.mcp_servers, fetched_at)


async def _insert_machines(
    conn: AsyncConnection,
    workspace_id: str,
    rows: cabc.Sequence[CachedMachineRow],
    fetched_at: str,
) -> None:
    """Insert bounded machine rows inside an open transaction."""
    sql = sa.text(
        "INSERT INTO lody_machines ("
        "workspace_id, machine_id, name, online_status, can_use, "
        "availability_json, capabilities_json, quota_json, fetched_at"
        ") VALUES (:ws, :id, :name, :online, :can_use, :avail, :caps, :quota, :ts)"
    )
    for item in rows[:MAX_LODY_CATALOGUE_ROWS]:
        await conn.execute(
            sql,
            {
                "ws": workspace_id,
                "id": item.machine_id,
                "name": item.name,
                "online": item.online_status,
                "can_use": 1 if item.can_use else 0,
                "avail": json.dumps(item.availability),
                "caps": json.dumps(item.capabilities),
                "quota": json.dumps(item.quota),
                "ts": fetched_at,
            },
        )


async def _insert_configs(
    conn: AsyncConnection,
    workspace_id: str,
    rows: cabc.Sequence[CachedAgentConfigRow],
    fetched_at: str,
) -> None:
    """Insert bounded agent-config rows inside an open transaction."""
    sql = sa.text(
        "INSERT INTO lody_agent_configs ("
        "workspace_id, agent_config_id, name, machine_id, cli_type, agent_type, "
        "run_config_json, availability_json, capability_status, fetched_at"
        ") VALUES (:ws, :id, :name, :mid, :cli, :atype, :rc, :avail, :cap, :ts)"
    )
    for item in rows[:MAX_LODY_CATALOGUE_ROWS]:
        await conn.execute(
            sql,
            {
                "ws": workspace_id,
                "id": item.agent_config_id,
                "name": item.name,
                "mid": item.machine_id,
                "cli": item.cli_type,
                "atype": item.agent_type,
                "rc": json.dumps(item.run_config),
                "avail": json.dumps(item.availability),
                "cap": item.capability_status,
                "ts": fetched_at,
            },
        )


async def _insert_roles(
    conn: AsyncConnection,
    workspace_id: str,
    rows: cabc.Sequence[CachedAgentRoleRow],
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
    rows: cabc.Sequence[CachedProjectRow],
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
    rows: cabc.Sequence[CachedMcpServerRow],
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


async def _fetch_rows(
    conn: AsyncConnection, sql: str, workspace_id: str
) -> list[sa.RowMapping]:
    """Execute one workspace-scoped catalogue SELECT and return row mappings.

    Returns
    -------
    list[sqlalchemy.RowMapping]
        Ordered rows for ``workspace_id``.
    """
    return list((await conn.execute(sa.text(sql), {"ws": workspace_id})).mappings())


async def read_cached_lody_catalogues(
    store: RemoteCacheStore, workspace_id: str
) -> dict[str, list[dict[str, object]]]:
    """Read all five cached Lody dispatch catalogues for ``workspace_id``.

    Returns
    -------
    dict[str, list[dict[str, object]]]
        CamelCase JSON-ready lists for machines, agent configs, agent roles,
        projects, and MCP servers.
    """
    async with store.engine.connect() as conn:
        m_rows = await _fetch_rows(
            conn,
            "SELECT machine_id, name, online_status, can_use, availability_json, "
            "capabilities_json, quota_json FROM lody_machines "
            "WHERE workspace_id = :ws ORDER BY name",
            workspace_id,
        )
        c_rows = await _fetch_rows(
            conn,
            "SELECT agent_config_id, name, machine_id, cli_type, agent_type, "
            "run_config_json, availability_json, capability_status "
            "FROM lody_agent_configs WHERE workspace_id = :ws ORDER BY name",
            workspace_id,
        )
        r_rows = await _fetch_rows(
            conn,
            "SELECT role_id, name, description, machine_id, machine_count, "
            "agent_config_id, visibility, revision, run_config_json, availability_json "
            "FROM lody_agent_roles WHERE workspace_id = :ws ORDER BY name",
            workspace_id,
        )
        p_rows = await _fetch_rows(
            conn,
            "SELECT project_id, name, kind, repo_full_name, machine_id, local_path "
            "FROM lody_projects WHERE workspace_id = :ws ORDER BY name",
            workspace_id,
        )
        s_rows = await _fetch_rows(
            conn,
            "SELECT server_id, name, metadata_json FROM lody_mcp_servers "
            "WHERE workspace_id = :ws ORDER BY name",
            workspace_id,
        )
    return {
        "machines": [
            {
                "machineId": str(r["machine_id"]),
                "name": str(r["name"]),
                "onlineStatus": str(r["online_status"]),
                "canUse": bool(r["can_use"]),
                "availability": json.loads(str(r["availability_json"])),
                "capabilities": json.loads(str(r["capabilities_json"])),
                "quota": json.loads(str(r["quota_json"])),
            }
            for r in m_rows
        ],
        "agentConfigs": [
            {
                "agentConfigId": str(r["agent_config_id"]),
                "name": str(r["name"]),
                "machineId": r["machine_id"],
                "cliType": str(r["cli_type"]),
                "agentType": str(r["agent_type"]),
                "runConfig": json.loads(str(r["run_config_json"])),
                "availability": json.loads(str(r["availability_json"])),
                "capabilityStatus": r["capability_status"],
            }
            for r in c_rows
        ],
        "agentRoles": [
            {
                "roleId": str(r["role_id"]),
                "name": str(r["name"]),
                "description": str(r["description"]),
                "machineId": r["machine_id"],
                "machineCount": int(r["machine_count"]),
                "agentConfigId": r["agent_config_id"],
                "visibility": str(r["visibility"]),
                "revision": int(r["revision"]),
                "runConfig": json.loads(str(r["run_config_json"])),
                "availability": json.loads(str(r["availability_json"])),
            }
            for r in r_rows
        ],
        "projects": [
            {
                "projectId": str(r["project_id"]),
                "name": str(r["name"]),
                "kind": str(r["kind"]),
                "repoFullName": r["repo_full_name"],
                "machineId": r["machine_id"],
                "localPath": r["local_path"],
            }
            for r in p_rows
        ],
        "mcpServers": [
            {
                "serverId": str(r["server_id"]),
                "name": str(r["name"]),
                "metadata": json.loads(str(r["metadata_json"])),
            }
            for r in s_rows
        ],
    }
