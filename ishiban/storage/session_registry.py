"""SQLite ownership bindings shared by discovery and the journal transaction.

Discovery and observation ingestion reserve a single public session ID for
each external reference. The observation_preparation module reserves the owner
before translating the session identity inside the write transaction.
"""

import dataclasses as dc
import sqlite3
import typing as typ
import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ishiban import diagnostics
from ishiban.session_registry import (
    ExternalSessionRef,
    SessionIdentityConflictError,
    SessionIds,
    legacy_references,
    public_candidate,
)
from ishiban.storage.models import session_bindings as bindings

if typ.TYPE_CHECKING:
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.domain import CatalogueEntry, Envelope
    from ishiban.session_registry import SessionIdFactory

    type ReservationOutcome = typ.Literal["reserved", "replayed"]


_LOGGER = diagnostics.get_logger(diagnostics.COLLECTOR)


@dc.dataclass(frozen=True, slots=True)
class Reservation:
    """Report a transaction-local result without claiming it was committed."""

    session_id: str
    outcome: ReservationOutcome


def new_public_id() -> str:
    """Generate a public ID for a new non-legacy session.

    Returns
    -------
    str
        A UUID independent of upstream identifiers.
    """
    return str(uuid.uuid4())


async def reserve_session(
    connection: AsyncConnection,
    workspace_id: str,
    ref: ExternalSessionRef,
    *,
    new_session_id: SessionIdFactory = new_public_id,
) -> Reservation:
    """Insert once and recover the winning identity on repeated discovery.

    For example, rediscovering a reserved parent returns its original ID.

    Returns
    -------
    Reservation
        The stable ID and whether this transaction inserted the binding.

    Raises
    ------
    SessionIdentityConflictError
        If a different owner holds the public key.
    IntegrityError
        If an unrelated integrity constraint fails.
    """
    identity = {
        "workspace_id": workspace_id,
        "provider_instance": ref.provider_instance,
        "upstream_workspace": ref.upstream_workspace,
        "external_id": ref.external_id,
    }
    candidate = public_candidate(workspace_id, ref, new_session_id)
    statement = sqlite_insert(bindings).values(**identity, session_id=candidate)
    try:
        result = await connection.execute(
            statement.on_conflict_do_nothing(index_elements=list(identity))
        )
    except IntegrityError as error:
        if (
            getattr(error.orig, "sqlite_errorcode", None)
            != sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY
        ):
            raise
        message = "identity_conflict"
        raise SessionIdentityConflictError(message) from None
    public = (
        await connection.execute(sa.select(bindings.c.session_id).filter_by(**identity))
    ).scalar_one()
    return Reservation(public, "reserved" if result.rowcount else "replayed")


async def bind_session(
    connection: AsyncConnection,
    workspace_id: str,
    ref: ExternalSessionRef,
    *,
    new_session_id: SessionIdFactory = new_public_id,
) -> str:
    """Handle discovery and journal commands inside their existing transaction.

    Returns
    -------
    str
        The stable public ID, including for a replayed discovery.

    Raises
    ------
    SessionIdentityConflictError
        If a collision requires the caller to roll back the entire family.
    """
    try:
        reservation = await reserve_session(
            connection, workspace_id, ref, new_session_id=new_session_id
        )
    except SessionIdentityConflictError:
        _LOGGER.warning(
            "operation=session_binding.reserve category=identity_conflict "
            f"workspace_tag={diagnostics.identity_tag(workspace_id)} "
            f"provider_tag={diagnostics.identity_tag(ref.provider_instance)} "
            "upstream_workspace_tag="
            f"{diagnostics.identity_tag(ref.upstream_workspace)} "
            f"external_tag={diagnostics.identity_tag(ref.external_id)}"
        )
        raise
    return reservation.session_id


async def bind_legacy(
    connection: AsyncConnection, workspace_id: str, record: CatalogueEntry | Envelope
) -> None:
    """Reserve an unqualified Lody ID inside its projection transaction.

    For example, a failed turn write also rolls back its new binding.
    """
    for ref in legacy_references(workspace_id, record):
        await bind_session(connection, workspace_id, ref)


@dc.dataclass(frozen=True, slots=True)
class StoredSessionRegistry:
    """Share the collector's write lock and engine for workspace ownership."""

    workspace_id: str
    engine: AsyncEngine
    write_lock: asyncio.Lock
    new_session_id: SessionIdFactory

    async def bind(
        self, ref: ExternalSessionRef, *, parent_external_id: str | None = None
    ) -> SessionIds:
        """Allocate a child and any missing parent in one transaction.

        For example, a later parent discovery reuses the child's parent ID.

        Returns
        -------
        SessionIds
            Public IDs scoped to the same provider and upstream workspace.
        """
        async with self.write_lock, self.engine.begin() as connection:
            session_id = await bind_session(
                connection, self.workspace_id, ref, new_session_id=self.new_session_id
            )
            parent = None
            if parent_external_id is not None:
                parent_ref = dc.replace(ref, external_id=parent_external_id)
                parent = await bind_session(
                    connection,
                    self.workspace_id,
                    parent_ref,
                    new_session_id=self.new_session_id,
                )
            return SessionIds(session_id, parent)

    async def owner(self, session_id: str) -> ExternalSessionRef | None:
        """Resolve an owner even after retirement without consulting live sources.

        For example, an unknown ID yields None even with a default provider.

        Returns
        -------
        ExternalSessionRef or None
            The exact upstream identity for this workspace, if bound.

        Raises
        ------
        SQLAlchemyError
            If SQLite cannot read the registry. This is distinct from absence.
        """
        query = sa.select(bindings).filter_by(
            workspace_id=self.workspace_id, session_id=session_id
        )
        try:
            async with self.engine.connect() as connection:
                row = (await connection.execute(query)).mappings().one_or_none()
        except SQLAlchemyError as error:
            error.add_note("operation=session_binding.owner")
            raise
        if row is None:
            return None
        return ExternalSessionRef(
            row["provider_instance"], row["upstream_workspace"], row["external_id"]
        )


async def accepts_enrichment(
    connection: AsyncConnection,
    workspace_id: str,
    session_id: str,
    expected: ExternalSessionRef,
) -> bool:
    """Verify the source inside the transaction that would append its evidence.

    Returns
    -------
    bool
        For example, a late default read cannot update a retained foreign row.
    """
    query = sa.select(bindings.c.session_id).filter_by(
        workspace_id=workspace_id,
        session_id=session_id,
        provider_instance=expected.provider_instance,
        upstream_workspace=expected.upstream_workspace,
        external_id=expected.external_id,
    )
    return await connection.scalar(query) is not None
