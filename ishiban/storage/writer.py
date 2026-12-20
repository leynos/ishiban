"""Serialize and dispatch atomic journal writes for one workspace.

SourceJournal and the enrichment writer share the same generation fence
before replay lookup. New observations use observation_preparation to translate
identities and session_events to persist their projections.
"""

import typing as typ

import sqlalchemy as sa

from ishiban import diagnostics
from ishiban.source_policy import COLLECTOR_PROVIDER, owns_collector
from ishiban.storage.health_phase import HealthWrite, is_stale_phase
from ishiban.storage.journal_writer import (
    JournalEvent,
    ValidatedEnvelope,
    finish_event,
    insert_event,
)
from ishiban.storage.models import collector_state
from ishiban.storage.observation_preparation import reserve_and_translate_observation
from ishiban.storage.projection_writer import (
    load_session_projection,
    save_session_projection,
)
from ishiban.storage.projections import apply_catalogue
from ishiban.storage.replay import replay_cursor
from ishiban.storage.serialization import utc_timestamp
from ishiban.storage.session_events import write_observation, write_removal, write_turn
from ishiban.storage.session_registry import bind_legacy
from ishiban.storage.source_fence import require_current_source

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.domain import CatalogueEntry
    from ishiban.session_registry import SessionIdFactory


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
        current = await self._collector_row(connection)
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
        await finish_event(connection, event_id, projection)
        return generation

    async def health(
        self,
        connection: AsyncConnection,
        state: str,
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
        current = await self._collector_row(connection)
        self._require_generation(current, generation)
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
        await finish_event(connection, event_id, projection)
        return HealthWrite(event_id, is_written=True)

    async def ingest(
        self, connection: AsyncConnection, incoming: ValidatedEnvelope, generation: int
    ) -> int:
        """Deduplicate, reserve ownership and project one event atomically.

        Returns
        -------
        int
            The original or newly committed local cursor.
        """
        current = await self._collector_row(connection)
        await require_current_source(connection, current, incoming, generation)
        duplicate = await replay_cursor(connection, self.workspace_id, incoming)
        if duplicate is not None:
            return duplicate
        incoming = await reserve_and_translate_observation(
            connection, self.workspace_id, incoming, self._new_session_id
        )
        return await self._write_event(connection, incoming, current, generation)

    async def _write_event(
        self,
        connection: AsyncConnection,
        incoming: ValidatedEnvelope,
        current: sa.RowMapping,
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
        if envelope.type in {"ready", "error"}:
            return await self._ingest_collector_event(
                connection, incoming, current, generation
            )
        if envelope.type in {"snapshot", "session.changed"}:
            return await write_observation(
                connection, self.workspace_id, incoming, generation
            )
        if envelope.type == "session.removed":
            return await write_removal(connection, self.workspace_id, incoming)
        if envelope.type in {"turn.started", "turn.finished"}:
            return await write_turn(connection, self.workspace_id, incoming, generation)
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
        current = await self._collector_row(connection)
        self._require_generation(current, generation)
        await bind_legacy(connection, self.workspace_id, entry)
        previous = await load_session_projection(
            connection, self.workspace_id, entry.session_id
        )
        projection = apply_catalogue(previous, entry, generation)
        if previous == projection:
            return None
        return await self._publish_projection(
            connection,
            projection,
            JournalEvent(
                source="lody.catalogue",
                provider_instance=COLLECTOR_PROVIDER,
                event_type="catalogue.changed",
                session_id=entry.session_id,
                payload=entry,
                received_at=utc_timestamp(),
            ),
        )

    async def native_provenance(
        self, connection: AsyncConnection, entry: CatalogueEntry, generation: int
    ) -> bool:
        """Publish native provenance against current nonremoved metadata only.

        The collector enforces the in-memory catalogue revision fence before
        this writer applies its generation and current-projection checks.

        Returns
        -------
        bool
            Whether a current session accepted the native provenance.
        """
        current = await self._collector_row(connection)
        self._require_generation(current, generation)
        previous = await load_session_projection(
            connection, self.workspace_id, entry.session_id
        )
        if previous is None or previous.get("removed") is True:
            return False
        projection = dict(previous)
        projection["hasBackgroundTask"] = entry.has_background_task
        projection["backgroundTaskSources"] = list(entry.background_task_sources)
        if projection != previous:
            await self._publish_projection(
                connection,
                projection,
                JournalEvent(
                    source="lody.status",
                    provider_instance=COLLECTOR_PROVIDER,
                    event_type="background.changed",
                    session_id=entry.session_id,
                    payload={
                        "sessionId": entry.session_id,
                        "hasBackgroundTask": entry.has_background_task,
                        "backgroundTaskSources": entry.background_task_sources,
                    },
                    received_at=utc_timestamp(),
                ),
            )
        return True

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
        event_id = await insert_event(
            connection,
            self.workspace_id,
            event,
        )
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
    ) -> int:
        """Record source readiness or failure as a collector projection.

        Returns
        -------
        int
            The local cursor for the collector state change.
        """
        envelope = incoming.envelope
        state = "catalogue_ready" if envelope.type == "ready" else "error"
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
        if not owns_collector(incoming.provider_instance):
            diagnostics.get_logger(diagnostics.COLLECTOR).debug(
                "operation=source.health decision=deferred"
            )
            state = current["state"]
            generation = current["generation"]
            received_at = current["last_received_at"]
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
        await finish_event(connection, event_id, projection)
        return event_id

    async def _collector_row(self, connection: AsyncConnection) -> sa.RowMapping:
        """Load collector state or fail when initialization was skipped.

        Returns
        -------
        sqlalchemy.engine.RowMapping
            The configured workspace's collector state.

        Raises
        ------
        RuntimeError
            If initialization did not seed this workspace.
        """
        row = (
            (
                await connection.execute(
                    sa.select(collector_state).where(
                        collector_state.c.workspace_id == self.workspace_id
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise RuntimeError
        return row

    @staticmethod
    def _require_generation(current: sa.RowMapping, generation: int) -> None:
        """Reject writes from a superseded observer generation.

        Raises
        ------
        ValueError
            If the supplied generation is no longer current.
        """
        if int(current["generation"]) != generation:
            raise ValueError
