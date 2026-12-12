"""Typed ``msgspec`` decoders for read-only Lody workspace catalogue lists."""

import dataclasses as dc

import msgspec

from ishiban.protocol import ProtocolError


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


class _WireRepo(msgspec.Struct, rename="camel"):
    """One repository item returned by ``lody github list --json``."""

    id: int | str | None = None
    name: str = ""
    full_name: str = ""
    private: bool = False


class _WireGithubList(msgspec.Struct, rename="camel"):
    """Envelope returned by ``lody github list --json``."""

    ok: bool
    workspace_id: str
    repositories: list[_WireRepo]


class _WireMachine(msgspec.Struct, rename="camel"):
    """One machine item returned by ``lody machine list --json``."""

    id: str
    name: str
    online_status: str = "unknown"
    can_use: bool = False
    availability: dict[str, object] = msgspec.field(default_factory=dict)
    protocol_capabilities: dict[str, object] = msgspec.field(default_factory=dict)
    quota: list[dict[str, object]] = msgspec.field(default_factory=list)


class _WireAgentConfig(msgspec.Struct, rename="camel"):
    """One agent configuration item returned by ``lody agent-config list --json``."""

    id: str
    name: str
    cli_type: str = ""
    agent_type: str = ""
    machine_id: str | None = None
    run_config: dict[str, object] = msgspec.field(default_factory=dict)
    availability: dict[str, object] = msgspec.field(default_factory=dict)
    capability_status: str | None = None


class _WireAgentRole(msgspec.Struct, rename="camel"):
    """One agent role item returned by ``lody agent-role list --json``."""

    id: str
    name: str
    description: str = ""
    machine_id: str | None = None
    machine_count: int = 0
    agent_config_id: str | None = None
    visibility: str = "workspace"
    revision: int = 0
    run_config: dict[str, object] = msgspec.field(default_factory=dict)
    availability: dict[str, object] = msgspec.field(default_factory=dict)


class _WireProject(msgspec.Struct, rename="camel"):
    """One project item returned by ``lody project list --catalog --json``."""

    id: str
    name: str
    kind: str
    repo_full_name: str | None = None
    machine_id: str | None = None
    local_path: str | None = None


class _WireMcpServer(msgspec.Struct, rename="camel"):
    """One MCP server item returned by ``lody mcp list --json``."""

    id: str
    name: str


class _WireItemsEnvelope[T](msgspec.Struct, rename="camel"):
    """Paginated Lody resource-list envelope."""

    ok: bool
    workspace_id: str
    items: list[T]


def _decode_envelope[T](
    data: bytes, target_type: type[T], *, expected_workspace_id: str
) -> T:
    """Decode one Lody JSON envelope and enforce workspace identity.

    Returns
    -------
    T
        Decoded and validated envelope.

    Raises
    ------
    ProtocolError
        If JSON decoding fails or the envelope belongs to another workspace.
    """
    try:
        decoded = msgspec.json.decode(data, type=target_type)
    except msgspec.DecodeError as error:
        message = "Lody catalogue response did not match expected schema."
        raise ProtocolError(message) from error
    if not bool(getattr(decoded, "ok", False)) or (
        str(getattr(decoded, "workspace_id", "")) != expected_workspace_id
    ):
        message = "Lody catalogue response failed workspace validation."
        raise ProtocolError(message)
    return decoded


def decode_github_repositories(
    data: bytes, *, expected_workspace_id: str
) -> tuple[CachedWorkspaceRepoLink, ...]:
    """Decode ``lody github list --json`` into normalized workspace repo links.

    Returns
    -------
    tuple[CachedWorkspaceRepoLink, ...]
        Normalized repository links with integer IDs where provided.
    """
    env = _decode_envelope(
        data, _WireGithubList, expected_workspace_id=expected_workspace_id
    )
    return tuple(
        CachedWorkspaceRepoLink(
            full_name=item.full_name.strip().lower(),
            github_repo_id=item.id if isinstance(item.id, int) else None,
            is_private=bool(item.private),
        )
        for item in env.repositories
        if "/" in item.full_name.strip()
    )


def decode_machines(
    data: bytes, *, expected_workspace_id: str
) -> tuple[CachedMachineRow, ...]:
    """Decode ``lody machine list --json`` into cached machine rows.

    Returns
    -------
    tuple[CachedMachineRow, ...]
        Validated machine entries for the expected workspace.
    """
    env = _decode_envelope(
        data,
        _WireItemsEnvelope[_WireMachine],
        expected_workspace_id=expected_workspace_id,
    )
    return tuple(
        CachedMachineRow(
            machine_id=item.id,
            name=item.name,
            online_status=item.online_status,
            can_use=item.can_use,
            availability=item.availability,
            capabilities=item.protocol_capabilities,
            quota=item.quota,
        )
        for item in env.items
    )


def decode_agent_configs(
    data: bytes, *, expected_workspace_id: str
) -> tuple[CachedAgentConfigRow, ...]:
    """Decode ``lody agent-config list --json`` into cached agent-config rows.

    Returns
    -------
    tuple[CachedAgentConfigRow, ...]
        Validated agent-config entries for the expected workspace.
    """
    env = _decode_envelope(
        data,
        _WireItemsEnvelope[_WireAgentConfig],
        expected_workspace_id=expected_workspace_id,
    )
    return tuple(
        CachedAgentConfigRow(
            agent_config_id=item.id,
            name=item.name,
            machine_id=item.machine_id,
            cli_type=item.cli_type,
            agent_type=item.agent_type,
            run_config=item.run_config,
            availability=item.availability,
            capability_status=item.capability_status,
        )
        for item in env.items
    )


def decode_agent_roles(
    data: bytes, *, expected_workspace_id: str
) -> tuple[CachedAgentRoleRow, ...]:
    """Decode ``lody agent-role list --json`` into cached agent-role rows.

    Returns
    -------
    tuple[CachedAgentRoleRow, ...]
        Validated agent-role entries for the expected workspace.
    """
    env = _decode_envelope(
        data,
        _WireItemsEnvelope[_WireAgentRole],
        expected_workspace_id=expected_workspace_id,
    )
    return tuple(
        CachedAgentRoleRow(
            role_id=item.id,
            name=item.name,
            description=item.description,
            machine_id=item.machine_id,
            machine_count=max(0, item.machine_count),
            agent_config_id=item.agent_config_id,
            visibility=item.visibility,
            revision=max(0, item.revision),
            run_config=item.run_config,
            availability=item.availability,
        )
        for item in env.items
    )


def decode_projects(
    data: bytes, *, expected_workspace_id: str
) -> tuple[CachedProjectRow, ...]:
    """Decode ``lody project list --catalog --json`` into cached project rows.

    Returns
    -------
    tuple[CachedProjectRow, ...]
        Validated project rows preserving ``local`` vs ``github`` kinds.
    """
    env = _decode_envelope(
        data,
        _WireItemsEnvelope[_WireProject],
        expected_workspace_id=expected_workspace_id,
    )
    return tuple(
        CachedProjectRow(
            project_id=item.id,
            name=item.name,
            kind=item.kind,
            repo_full_name=item.repo_full_name,
            machine_id=item.machine_id,
            local_path=item.local_path,
        )
        for item in env.items
        if item.kind in {"local", "github"}
    )


def decode_mcp_servers(
    data: bytes, *, expected_workspace_id: str
) -> tuple[CachedMcpServerRow, ...]:
    """Decode ``lody mcp list --json`` into cached MCP server rows.

    Returns
    -------
    tuple[CachedMcpServerRow, ...]
        Validated MCP server entries for the expected workspace.
    """
    env = _decode_envelope(
        data,
        _WireItemsEnvelope[_WireMcpServer],
        expected_workspace_id=expected_workspace_id,
    )
    return tuple(
        CachedMcpServerRow(server_id=item.id, name=item.name, metadata={})
        for item in env.items
    )
