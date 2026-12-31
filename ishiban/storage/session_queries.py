"""Bind read-only session queries and a separate native publication command.

Both use the same workspace-bound store and translate operational failures at
the adapter boundary. Only collector composition requests the command.
"""

import dataclasses as dc
import types
import typing as typ

from ishiban import domain
from ishiban.session_read_ports import SessionQueries
from ishiban.storage.activity_projection import projection_revision
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.projection_evidence import (
    execution_basis,
    projection_activity_watermark,
    projection_enrichment_fence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import session_registry
    from ishiban.session_read_ports import PublishNative
    from ishiban.storage.store import Store


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class CapturedProjection:
    """Retain display metadata only for this exact observation's adapter callbacks.

    A workspace-wide lookup by session ID could pair a delayed observation
    with a newer row. The captured row expires with this projection instead.
    """

    facts: domain.SessionProjection
    row: cabc.Mapping[str, object] = dc.field(repr=False, compare=False)


def session_projection(row: dict[str, object]) -> domain.SessionProjection:
    """Decode only the facts consumed by session reads.

    Returns
    -------
    SessionProjection
        For example, a legacy row without a revision starts at zero.
    """
    state = row.get("state")
    revision = projection_revision(row) if "lastEventId" in row else 0
    generation = row.get("lastEvidenceGeneration")
    config_id = row.get("_agentConfigId")
    return domain.SessionProjection(
        session_id=str(row["sessionId"]),
        state=state if isinstance(state, str) else None,
        removed=row.get("removed") is True,
        basis=execution_basis(row),
        activity_revision=projection_activity_watermark(row) or 0,
        enrichment_revision=projection_enrichment_fence(row),
        event_revision=revision,
        message_revision=projection_message_revision(row),
        machine_id=str(row.get("machineId", "")),
        title=str(row.get("title", "")),
        archived=row.get("archived") is True,
        last_evidence_generation=generation if type(generation) is int else None,
        agent_config_id=config_id if isinstance(config_id, str) else None,
    )


def captured_projection(row: dict[str, object]) -> CapturedProjection:
    """Pair facts with the original display metadata for the activity adapter.

    Returns
    -------
    CapturedProjection
        For example, another lookup can never replace this result's title.
    """
    return CapturedProjection(
        facts=session_projection(row), row=types.MappingProxyType(row.copy())
    )


def projection_row(view: CapturedProjection) -> dict[str, object]:
    """Materialize a private copy for an adapter that consumes stored fields.

    Returns
    -------
    dict
        For example, encoding a frame cannot mutate the captured snapshot.
    """
    return dict(view.row)


def session_queries(store: Store) -> SessionQueries:
    """Expose only the local facts required for a session read.

    Returns
    -------
    SessionQueries
        For example, a peer generation comes from its upstream workspace.
    """

    async def generation(owner: session_registry.ExternalSessionRef) -> int | None:
        """Read the owner's current connection.

        Returns
        -------
        int or None
            For example, an unattached peer has no generation.
        """
        return await storage_call(store.current_generation(owner))

    async def projection(session_id: str) -> domain.SessionProjection | None:
        """Read the current execution evidence.

        Returns
        -------
        SessionProjection or None
            For example, an unknown public session has no projection.
        """
        row = await storage_call(store.session_projection(session_id))
        return session_projection(row) if row is not None else None

    return SessionQueries(
        workspace_id=store.workspace_id,
        owner=lambda session_id: storage_call(store.registry.owner(session_id)),
        generation=generation,
        projection=projection,
        sweep_entries=lambda providers: storage_call(
            store.registry.sweep_entries(providers)
        ),
    )


def native_publisher(store: Store) -> PublishNative:
    """Bind native membership publication independently of session queries.

    Returns
    -------
    PublishNative
        For example, collector wiring supplies this command to peer sweeps.
    """

    async def publish(
        owner: session_registry.ExternalSessionRef,
        update: domain.NativeUpdate,
        generation: int,
    ) -> domain.NativeCommit | None:
        """Publish under the owner's transaction fence.

        Returns
        -------
        domain.NativeCommit or None
            For example, a superseded generation cannot commit.
        """
        journal = store.journal(
            owner.provider_instance, upstream_workspace=owner.upstream_workspace
        )
        return await storage_call(journal.native_provenance(update, generation))

    return publish
