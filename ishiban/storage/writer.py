"""Serialize and dispatch atomic journal writes for one workspace.

SourceFence validates primary and secondary workers before replay lookup.
New observations use observation_preparation to translate
identities and session_events to persist their projections.
"""

import typing as typ

from ishiban.domain import CatalogueEntry, NativeCommit, NativeUpdate
from ishiban.source_health import HealthReport, HealthState, HealthWrite, is_stale_phase
from ishiban.source_policy import COLLECTOR_PROVIDER, owns_collector
from ishiban.storage import session_events as events
from ishiban.storage.background_sources import (
    merge_native_sources,
    retain_peer_native_status,
)
from ishiban.storage.health_queries import require_collector, with_sources
from ishiban.storage.journal_writer import (
    JournalEvent,
    ValidatedEnvelope,
    catalogue_event,
    finish_event,
    insert_event,
    native_event,
)
from ishiban.storage.models import collector_state
from ishiban.storage.observation_preparation import reserve_and_translate_observation
from ishiban.storage.projection_evidence import execution_basis
from ishiban.storage.projection_writer import (
    load_session_projection,
    save_session_projection,
)
from ishiban.storage.projections import apply_catalogue
from ishiban.storage.replay import replay_cursor
from ishiban.storage.serialization import utc_timestamp
from ishiban.storage.session_registry import bind_legacy
from ishiban.storage.source_fence import require_current_source, require_generation
from ishiban.storage.source_health import (
    HealthTransition,
    Receipt,
    record_receipt,
    update_source,
)

if typ.TYPE_CHECKING:
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.session_registry import SessionIdFactory


class IngestResult(typ.NamedTuple):
    """Return the cursor and any peer phase to announce after commit."""

    cursor: int
    transition: HealthState | None = None


class JournalWriter:
    """Write source rows and their post-event projections transactionally."""

    def __init__(self, workspace_id: str, new_session_id: SessionIdFactory) -> None:
        """Bind journal writes to one configured workspace."""
        self.workspace_id = workspace_id
        self._new_session_id = new_session_id

    async def begin_generation(self, connection: AsyncConnection) -> int:
        """Persist a connecting health event and return the new generation.

        Returns
        -------
        int
            The new local collector generation.
        """
        current = await require_collector(connection, self.workspace_id)
        generation = int(current["generation"]) + 1
        event_id = await insert_event(
            connection,
            self.workspace_id,
            JournalEvent(
                source="collector",
                provider_instance=COLLECTOR_PROVIDER,
                event_type="generation.started",
                payload={"generation": generation},
                received_at=utc_timestamp(),
            ),
        )
        projection = {
            "state": "connecting",
            "generation": generation,
            "lastError": None,
            "lastReceivedAt": current["last_received_at"],
        }
        await connection.execute(
            collector_state
            .update()
            .where(collector_state.c.workspace_id == self.workspace_id)
            .values(
                generation=generation,
                state="connecting",
                last_error=None,
                last_event_id=event_id,
            )
        )
        projection = await with_sources(connection, self.workspace_id, projection)
        await finish_event(connection, event_id, projection)
        return generation

    async def health(
        self,
        connection: AsyncConnection,
        state: HealthState,
        generation: int,
        error: str | None,
    ) -> HealthWrite:
        """Persist collector health without changing session evidence.

        Returns
        -------
        HealthWrite
            Whether the write landed, and the cursor it left behind. A stale
            captured phase is reported as ``is_written=False`` rather than
            silently returning the newer cursor, so a caller can tell a
            discarded write from a committed one.
        """
        current = await require_collector(connection, self.workspace_id)
        require_generation(generation, int(current["generation"]))
        if is_stale_phase(str(current["state"]), state):
            return HealthWrite(int(current["last_event_id"] or 0), is_written=False)
        bounded_error = error[:500] if error is not None else None
        event_id = await insert_event(
            connection,
            self.workspace_id,
            JournalEvent(
                source="collector",
                provider_instance=COLLECTOR_PROVIDER,
                event_type="health.changed",
                payload={
                    "state": state,
                    "generation": generation,
                    "error": bounded_error,
                },
                received_at=utc_timestamp(),
            ),
        )
        projection = {
            "state": state,
            "generation": generation,
            "lastError": bounded_error,
            "lastReceivedAt": current["last_received_at"],
        }
        await connection.execute(
            collector_state
            .update()
            .where(collector_state.c.workspace_id == self.workspace_id)
            .values(state=state, last_error=bounded_error, last_event_id=event_id)
        )
        projection = await with_sources(connection, self.workspace_id, projection)
        await finish_event(connection, event_id, projection)
        return HealthWrite(event_id, is_written=True)

    async def ingest(
        self, connection: AsyncConnection, incoming: ValidatedEnvelope, generation: int
    ) -> IngestResult:
        """Deduplicate, reserve ownership and project one event atomically.

        Returns
        -------
        IngestResult
            For example, a duplicate returns its cursor without a transition.
        """
        current = await require_collector(connection, self.workspace_id)
        await require_current_source(connection, current, incoming, generation)
        duplicate = await replay_cursor(connection, self.workspace_id, incoming)
        if duplicate is not None:
            return IngestResult(duplicate)
        incoming = await reserve_and_translate_observation(
            connection, self.workspace_id, incoming, self._new_session_id
        )
        if incoming.envelope.type in {"ready", "error"}:
            return await self._ingest_collector_event(
                connection, incoming, current, generation
            )
        cursor = await self._write_event(connection, incoming, generation)
        return IngestResult(cursor)

    async def _write_event(
        self,
        connection: AsyncConnection,
        incoming: ValidatedEnvelope,
        generation: int,
    ) -> int:
        """Route a validated, nonduplicate event to its projection writer.

        For example, turn transitions use the same generation-aware writer.

        Returns
        -------
        int
            The new journal cursor assigned by the selected writer.

        Raises
        ------
        ValueError
            If no writer supports this event type.
        """
        envelope = incoming.envelope
        if envelope.type in {"snapshot", "session.changed"}:
            return await events.write_observation(
                connection, self.workspace_id, incoming, generation
            )
        if envelope.type == "session.removed":
            return await events.write_removal(connection, self.workspace_id, incoming)
        if envelope.type in {"turn.started", "turn.finished"}:
            return await events.write_turn(
                connection, self.workspace_id, incoming, generation
            )
        raise ValueError

    async def catalogue(
        self,
        connection: AsyncConnection,
        entry: CatalogueEntry,
        generation: int,
    ) -> int | None:
        """Reserve ownership and publish only changed catalogue metadata.

        Check bindings before loading even an unchanged projection. An ID
        collision must fail before another owner's metadata can be reused.

        Returns
        -------
        int or None
            The local cursor, or ``None`` when no public field changed.
        """
        current = await require_collector(connection, self.workspace_id)
        require_generation(generation, int(current["generation"]))
        await bind_legacy(connection, self.workspace_id, entry)
        return await self.publish_catalogue(
            connection, entry, (COLLECTOR_PROVIDER, generation)
        )

    async def publish_catalogue(
        self, connection: AsyncConnection, entry: CatalogueEntry, scope: tuple[str, int]
    ) -> int | None:
        """Publish an already bound entry under the caller's generation fence.

        Returns
        -------
        int or None
            For example, unchanged metadata emits no new revision.
        """
        provider, generation = scope
        previous = await load_session_projection(
            connection, self.workspace_id, entry.session_id
        )
        entry = retain_peer_native_status(provider, entry, previous)
        projection = apply_catalogue(previous, entry, generation)
        events.stamp_provider(projection, provider)
        if previous == projection:
            return None
        return await self._publish_projection(
            connection,
            projection,
            catalogue_event(entry, provider),
        )

    async def native_provenance(
        self,
        connection: AsyncConnection,
        update: NativeUpdate,
        generation: int,
        *,
        provider_instance: str = COLLECTOR_PROVIDER,
    ) -> NativeCommit | None:
        """Publish native provenance against current nonremoved metadata only.

        For example, a new turn supersedes a result waiting to publish.

        Returns
        -------
        NativeCommit or None
            The accepted source list and whether it changed, or no current row.
        """
        if owns_collector(provider_instance):
            current = await require_collector(connection, self.workspace_id)
            require_generation(generation, int(current["generation"]))
        entry = update.entry
        previous = await load_session_projection(
            connection, self.workspace_id, entry.session_id
        )
        if previous is None or update.basis is None:
            return None
        if execution_basis(previous) != update.basis:
            return None
        if previous.get("providerInstance", COLLECTOR_PROVIDER) != provider_instance:
            return None
        merged = merge_native_sources(provider_instance, entry, previous)
        if merged is None:
            return None
        projection = dict(previous)
        projection["hasBackgroundTask"] = merged.has_background_task
        projection["backgroundTaskSources"] = list(merged.background_task_sources)
        changed = projection != previous
        if changed:
            await self._publish_projection(
                connection, projection, native_event(merged, provider_instance)
            )
        return NativeCommit(merged, changed)

    async def _publish_projection(
        self,
        connection: AsyncConnection,
        projection: dict[str, object],
        event: JournalEvent,
    ) -> int:
        """Append an explicit publication event with its resulting public view.

        Returns
        -------
        int
            The committed journal cursor for this projection revision.
        """
        event_id = await insert_event(connection, self.workspace_id, event)
        projection["lastEventId"] = event_id
        await save_session_projection(connection, self.workspace_id, projection)
        await finish_event(connection, event_id, projection)
        await connection.execute(
            collector_state
            .update()
            .where(collector_state.c.workspace_id == self.workspace_id)
            .values(last_event_id=event_id)
        )
        return event_id

    async def _ingest_collector_event(
        self,
        connection: AsyncConnection,
        incoming: ValidatedEnvelope,
        current: sa.RowMapping,
        generation: int,
    ) -> IngestResult:
        """Record source readiness or failure as a collector projection.

        Returns
        -------
        IngestResult
            A late ready event advances the cursor without a transition.
        """
        envelope = incoming.envelope
        state: HealthState = "catalogue_ready" if envelope.type == "ready" else "error"
        received_at = utc_timestamp()
        event_id = await insert_event(
            connection,
            self.workspace_id,
            JournalEvent(
                source="collector",
                provider_instance=incoming.provider_instance,
                event_type=envelope.type,
                stream_id=envelope.stream_id,
                sequence=envelope.sequence,
                observed_at=envelope.observed_at,
                payload=envelope,
                received_at=received_at,
                raw_payload=incoming.raw_payload,
            ),
        )
        transition = None
        if not owns_collector(incoming.provider_instance):
            summary = "Source reported an error." if state == "error" else None
            identity = (self.workspace_id, incoming.provider_instance)
            decision = await update_source(
                connection, identity, HealthReport(state, summary)
            )
            if decision is HealthTransition.CHANGED:
                transition = state
            # Even a late ready phase delivers a new, committed heartbeat.
            await record_receipt(
                connection, identity, Receipt(received_at, event_id), target="source"
            )
            received_at = current["last_received_at"]
            state = current["state"]
            generation = current["generation"]
        projection = {
            "state": state,
            "generation": generation,
            "lastError": current["last_error"],
            "lastReceivedAt": received_at,
        }
        await connection.execute(
            collector_state
            .update()
            .where(collector_state.c.workspace_id == self.workspace_id)
            .values(state=state, last_received_at=received_at, last_event_id=event_id)
        )
        projection = await with_sources(connection, self.workspace_id, projection)
        await finish_event(connection, event_id, projection)
        return IngestResult(event_id, transition)
