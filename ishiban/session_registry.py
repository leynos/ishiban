"""Define the provider-independent session identity contract.

ExternalSessionRef identifies the upstream owner. SessionIds names the public
child and parent. LEGACY_PROVIDER preserves the original workspace's raw IDs.
Store.registry exposes the SessionRegistry port through StoredSessionRegistry
in ishiban.storage.session_registry, which commits bindings with projections.
"""

import dataclasses as dc
import typing as typ

from ishiban.domain import CatalogueEntry

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import Envelope

    type SessionIdFactory = cabc.Callable[[], str]

# Migration 0004 freezes this literal as a historical snapshot. Importing
# current policy there would change which owners a downgrade could restore.
LEGACY_PROVIDER = "lody-default"


class SessionIdentityConflictError(ValueError):
    """A different external session already owns the candidate public ID."""


@dc.dataclass(frozen=True, slots=True)
class ExternalSessionRef:
    """Identify one session in a durable provider instance's own namespace."""

    provider_instance: str
    upstream_workspace: str
    external_id: str

    def __post_init__(self) -> None:
        """Reject empty identity components without trimming opaque values.

        Raises
        ------
        ValueError
            If the reference would conflate an absent identity with a session.
        """
        for field in dc.fields(self):
            if not getattr(self, field.name):
                message = f"Empty session reference component: {field.name}."
                raise ValueError(message)


@dc.dataclass(frozen=True, slots=True)
class SessionIds:
    """Hold the public session and optional parent IDs for a discovery."""

    session_id: str
    parent_session_id: str | None


class SessionRegistry(typ.Protocol):
    """Bind discoveries and resolve owners within one Ishiban workspace."""

    async def bind(
        self, ref: ExternalSessionRef, *, parent_external_id: str | None = None
    ) -> SessionIds:
        """Reserve stable public IDs, including a parent that may arrive later.

        Raises
        ------
        SessionIdentityConflictError
            If the child or parent would replace a different public owner.
        """
        ...

    async def owner(self, session_id: str) -> ExternalSessionRef | None:
        """Resolve the original owner or return None without trying other sources.

        Raises
        ------
        StorageUnavailableError
            If ownership cannot be read. Only absence yields None.
        """
        ...

    async def owners(self, session_ids: set[str]) -> dict[str, ExternalSessionRef]:
        """Resolve a board batch without reading unrelated provider configuration.

        Raises
        ------
        StorageUnavailableError
            If any batch fails. Only unbound IDs are absent from a result.
        """
        ...


def legacy_owner(workspace_id: str, session_id: str) -> ExternalSessionRef:
    """Construct the exact identity accepted by the original adapter.

    Returns
    -------
    ExternalSessionRef
        For example, a legacy session keeps its public ID upstream.
    """
    return ExternalSessionRef(LEGACY_PROVIDER, workspace_id, session_id)


async def belongs_to_legacy(
    lookup: cabc.Callable[[str], cabc.Awaitable[ExternalSessionRef | None]],
    workspace_id: str,
    session_id: str,
) -> bool:
    """Select the original adapter only for its registered identities.

    Returns
    -------
    bool
        For example, a retired owner cannot supply a default CLI operand.
    """
    owner = await lookup(session_id)
    return owner == legacy_owner(workspace_id, session_id)


def public_candidate(
    workspace_id: str, ref: ExternalSessionRef, new_session_id: SessionIdFactory
) -> str:
    """Preserve the original namespace and allocate elsewhere.

    Returns
    -------
    str
        For example, the same Lody instance in a different workspace needs
        a generated ID. An existing binding always supersedes this candidate.
    """
    if ref == legacy_owner(workspace_id, ref.external_id):
        return ref.external_id
    return new_session_id()


def _target_id(record: Envelope) -> str | None:
    """Validate both identity locations before choosing a projection target.

    Returns
    -------
    str or None
        For example, a turn targets the top-level session identifier.

    Raises
    ------
    ValueError
        If an embedded session contradicts the target.
    """
    embedded = record.session.session_id if record.session else None
    if embedded is not None and record.session_id not in {None, embedded}:
        message = "Conflicting session identities."
        raise ValueError(message)
    return record.session_id or embedded


def legacy_references(
    workspace_id: str, record: CatalogueEntry | Envelope
) -> tuple[ExternalSessionRef, ...]:
    """Select the session identities required for one legacy journal write.

    Returns
    -------
    tuple of ExternalSessionRef
        For example, readiness targets no sessions, even with an incidental ID.
    """
    if isinstance(record, CatalogueEntry):
        identifiers = (record.session_id, record.parent_session_id)
    elif record.type in {"ready", "error"}:
        return ()
    else:
        identifiers = (_target_id(record), None)
    return tuple(
        legacy_owner(workspace_id, identifier)
        for identifier in identifiers
        if identifier
    )
