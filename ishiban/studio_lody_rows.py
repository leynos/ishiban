"""Typed cache rows for read-only Lody workspace catalogues."""

import dataclasses as dc


@dc.dataclass(frozen=True, slots=True)
class CachedMachineRow:
    """One Lody machine row for ``lody_machines``."""

    machine_id: str
    name: str
    online_status: str
    can_use: bool
    availability: dict[str, object]
    capabilities: dict[str, object]
    quota: list[dict[str, object]]


@dc.dataclass(frozen=True, slots=True)
class CachedAgentConfigRow:
    """One Lody agent configuration row for ``lody_agent_configs``."""

    agent_config_id: str
    name: str
    machine_id: str | None
    cli_type: str
    agent_type: str
    run_config: dict[str, object]
    availability: dict[str, object]
    capability_status: str | None


@dc.dataclass(frozen=True, slots=True)
class CachedAgentRoleRow:
    """One Lody agent role row for ``lody_agent_roles``."""

    role_id: str
    name: str
    description: str
    machine_id: str | None
    machine_count: int
    agent_config_id: str | None
    visibility: str
    revision: int
    run_config: dict[str, object]
    availability: dict[str, object]


@dc.dataclass(frozen=True, slots=True)
class CachedProjectRow:
    """One Lody project row for ``lody_projects``."""

    project_id: str
    name: str
    kind: str
    repo_full_name: str | None
    machine_id: str | None
    local_path: str | None


@dc.dataclass(frozen=True, slots=True)
class CachedMcpServerRow:
    """One Lody MCP server row for ``lody_mcp_servers``."""

    server_id: str
    name: str
    metadata: dict[str, object]


@dc.dataclass(frozen=True, slots=True)
class CachedWorkspaceRepoLink:
    """One repository linked to a Lody workspace via ``lody github list``."""

    full_name: str
    github_repo_id: int | None
    is_private: bool


@dc.dataclass(frozen=True, slots=True)
class LodyCatalogueBatch:
    """Complete snapshot of all five Lody dispatch catalogues for one workspace."""

    machines: tuple[CachedMachineRow, ...]
    agent_configs: tuple[CachedAgentConfigRow, ...]
    agent_roles: tuple[CachedAgentRoleRow, ...]
    projects: tuple[CachedProjectRow, ...]
    mcp_servers: tuple[CachedMcpServerRow, ...]
