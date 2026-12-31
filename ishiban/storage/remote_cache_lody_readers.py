"""Read workspace-scoped cached Lody catalogue projections."""

import dataclasses as dc
import json
import typing as typ

import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.storage.remote_cache import RemoteCacheStore


class ConfigurationLabel(typ.NamedTuple):
    """What one agent configuration is called and which agent it runs."""

    name: str
    agent_type: str | None = None


class LabelCache(typ.Protocol):
    """Name the parts of Studio's service that own its disposable cache."""

    cache: RemoteCacheStore

    async def initialize(self) -> None:
        """Open the cache if no Studio request has done so yet."""
        ...


@dc.dataclass(frozen=True, slots=True)
class _CatalogueRows:
    """Keep five workspace-scoped result sets together for projection."""

    machines: list[sa.RowMapping]
    configs: list[sa.RowMapping]
    roles: list[sa.RowMapping]
    projects: list[sa.RowMapping]
    servers: list[sa.RowMapping]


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


async def read_cached_config_label(
    studio: LabelCache, key: tuple[str, str], *, max_age_seconds: int
) -> ConfigurationLabel | None:
    """Read one configuration's label if its snapshot is recent enough.

    ``key`` names the workspace and then the configuration.

    Returns
    -------
    ConfigurationLabel or None
        None for a miss, an old snapshot, or a cache that cannot be opened.
    """
    workspace_id, config_id = key
    try:
        await studio.initialize()
        store = studio.cache
        async with store.engine.connect() as conn:
            row = (
                await conn.execute(
                    sa.text(
                        "SELECT name, agent_type FROM lody_agent_configs "
                        "WHERE workspace_id = :ws AND agent_config_id = :id "
                        "AND fetched_at > :oldest"
                    ),
                    {
                        "ws": workspace_id,
                        "id": config_id,
                        "oldest": store.clock.after_iso(-max_age_seconds),
                    },
                )
            ).first()
    except RuntimeError, sa_exc.SQLAlchemyError, OSError:
        # The cache is disposable, and a closed one raises RuntimeError.
        return None
    if row is None or not row.name:
        return None
    return ConfigurationLabel(row.name, row.agent_type or None)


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
    return _project_catalogues(_CatalogueRows(m_rows, c_rows, r_rows, p_rows, s_rows))


def _project_catalogues(rows: _CatalogueRows) -> dict[str, list[dict[str, object]]]:
    """Convert the five bounded row groups to JSON-ready Studio catalogues.

    Returns
    -------
    dict[str, list[dict[str, object]]]
        CamelCase catalogue rows preserving their original ordering.
    """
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
            for r in rows.machines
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
            for r in rows.configs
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
            for r in rows.roles
        ],
        "projects": _project_projects(rows.projects),
        "mcpServers": _project_servers(rows.servers),
    }


def _project_projects(rows: list[sa.RowMapping]) -> list[dict[str, object]]:
    """Project cached project rows to the Studio wire shape.

    Returns
    -------
    list[dict[str, object]]
        JSON-ready project rows.
    """
    return [
        {
            "projectId": str(r["project_id"]),
            "name": str(r["name"]),
            "kind": str(r["kind"]),
            "repoFullName": r["repo_full_name"],
            "machineId": r["machine_id"],
            "localPath": r["local_path"],
        }
        for r in rows
    ]


def _project_servers(rows: list[sa.RowMapping]) -> list[dict[str, object]]:
    """Project cached MCP server rows to the Studio wire shape.

    Returns
    -------
    list[dict[str, object]]
        JSON-ready server rows.
    """
    return [
        {
            "serverId": str(r["server_id"]),
            "name": str(r["name"]),
            "metadata": json.loads(str(r["metadata_json"])),
        }
        for r in rows
    ]
