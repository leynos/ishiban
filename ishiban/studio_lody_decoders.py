"""Typed ``msgspec`` decoders for read-only Lody workspace catalogue lists."""

import typing as typ

import msgspec

from ishiban.protocol import ProtocolError
from ishiban.studio_lody_rows import (
    CachedAgentConfigRow,
    CachedAgentRoleRow,
    CachedMachineRow,
    CachedMcpServerRow,
    CachedProjectRow,
    CachedWorkspaceRepoLink,
)
from ishiban.studio_lody_rows import (
    LodyCatalogueBatch as LodyCatalogueBatch,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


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


def _decode_items[Wire, Row](
    data: bytes,
    envelope_type: type[_WireItemsEnvelope[Wire]],
    expected_workspace_id: str,
    project: cabc.Callable[[Wire], Row],
) -> tuple[Row, ...]:
    """Validate one item envelope before projecting its cached rows.

    Returns
    -------
    tuple[Row, ...]
        Validated cache rows from the expected workspace.
    """
    envelope = _decode_envelope(
        data, envelope_type, expected_workspace_id=expected_workspace_id
    )
    return tuple(project(item) for item in envelope.items)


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
    """Decode agent configs only from the expected workspace envelope.

    Returns
    -------
    tuple[CachedAgentConfigRow, ...]
        Validated agent configuration rows.
    """
    return _decode_items(
        data, _WireItemsEnvelope[_WireAgentConfig], expected_workspace_id, _config_row
    )


def _config_row(item: _WireAgentConfig) -> CachedAgentConfigRow:
    """Project one validated agent config onto its cached row.

    Returns
    -------
    CachedAgentConfigRow
        The validated cache projection.
    """
    return CachedAgentConfigRow(
        agent_config_id=item.id,
        name=item.name,
        machine_id=item.machine_id,
        cli_type=item.cli_type,
        agent_type=item.agent_type,
        run_config=item.run_config,
        availability=item.availability,
        capability_status=item.capability_status,
    )


def decode_agent_roles(
    data: bytes, *, expected_workspace_id: str
) -> tuple[CachedAgentRoleRow, ...]:
    """Decode agent roles only from the expected workspace envelope.

    Returns
    -------
    tuple[CachedAgentRoleRow, ...]
        Validated agent role rows.
    """
    envelope = _decode_envelope(
        data,
        _WireItemsEnvelope[_WireAgentRole],
        expected_workspace_id=expected_workspace_id,
    )
    return tuple(_role_row(item) for item in envelope.items)


def _role_row(item: _WireAgentRole) -> CachedAgentRoleRow:
    """Project one validated agent role onto its cached row.

    Returns
    -------
    CachedAgentRoleRow
        The validated cache projection.
    """
    return CachedAgentRoleRow(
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
    """Decode MCP servers only from the expected workspace envelope.

    Returns
    -------
    tuple[CachedMcpServerRow, ...]
        Validated MCP server rows.
    """
    return _decode_items(
        data,
        _WireItemsEnvelope[_WireMcpServer],
        expected_workspace_id,
        lambda item: CachedMcpServerRow(server_id=item.id, name=item.name, metadata={}),
    )
