"""Apply observations under the shared workspace lock.

Store.journal binds one source to JournalWriter. Disabled workers cannot write,
but the original source can still read its durable checkpoint.
"""

import dataclasses as dc
import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban.observation_journal import SourceIdentityError
from ishiban.session_registry import ExternalSessionRef
from ishiban.source_health import HealthReport, HealthState, HealthWrite
from ishiban.source_policy import owns_collector
from ishiban.storage import journal_writer
from ishiban.storage.database import health_transaction
from ishiban.storage.models import session_bindings, source_generations
from ishiban.storage.replay import stream_checkpoint
from ishiban.storage.serialization import utc_timestamp
from ishiban.storage.source_fence import (
    SourceFence,
    SourceRejections,
    require_generation,
)
from ishiban.storage.source_health import (
    collector_row,
    disable_conflict,
    log_transition,
    record_source_cursor,
    update_source,
)

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban import domain, observation
    from ishiban.storage.session_registry import StoredSessionRegistry
    from ishiban.storage.writer import JournalWriter


@dc.dataclass(frozen=True, slots=True)
class SourceJournal:
    """Bind a journal handle to one durable provider instance."""

    provider_instance: str
    upstream_workspace: str
    engine: AsyncEngine
    write_lock: asyncio.Lock
    writer: JournalWriter
    registry: StoredSessionRegistry
    require_initialized: cabc.Callable[[], None]
    begin_legacy: cabc.Callable[[], cabc.Awaitable[int]]
    rejections: SourceRejections
    _fence: SourceFence = dc.field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Validate the binding once before this handle can access its source."""
        fence = SourceFence(
            self.writer.workspace_id, self.provider_instance, self.upstream_workspace
        )
        fence.validate_binding()
        object.__setattr__(self, "_fence", fence)

    async def current_generation(self) -> int | None:
        """Capture the owner generation before reading its session.

        Returns
        -------
        int or None
            For example, an unconnected source cannot authorize a sweep.
        """
        self.require_initialized()
        async with self.engine.connect() as connection:
            return await self._fence.current_generation(connection)

    async def native_provenance(
        self, update: domain.NativeUpdate, generation: int
    ) -> domain.NativeCommit | None:
        """Guard a secondary source status publication inside the transaction.

        Returns
        -------
        NativeCommit or None
            For example, a reconnect rejects an older status result.
        """
        with self.rejections.command(self._fence, "native_provenance"):
            self.require_initialized()
            async with self.write_lock, self.engine.begin() as connection:
                active = await self._fence.bound_generation(
                    connection, supplied=generation
                )
                if active is None or active.writable != generation:
                    return None
                return await self.writer.native_provenance(
                    connection,
                    update,
                    generation,
                    provider_instance=self.provider_instance,
                )

    async def begin_generation(self) -> int:
        """Fence older workers of this source, even after a process restart.

        Returns
        -------
        int
            The ingestion token, starting at one for each source.

        Raises
        ------
        SourceIdentityError
            If a conflicting workspace disabled the stored source.
        """
        with self.rejections.command(self._fence, "begin_generation"):
            self.require_initialized()
            if owns_collector(self.provider_instance):
                return await self.begin_legacy()
            async with self.write_lock, self.engine.begin() as connection:
                table = source_generations
                identity = [table.c.workspace_id, table.c.provider_instance]
                statement = (
                    sqlite_insert(table)
                    .values(
                        workspace_id=self.writer.workspace_id,
                        provider_instance=self.provider_instance,
                        upstream_workspace=self.upstream_workspace,
                        generation=1,
                        state="connecting",
                    )
                    .on_conflict_do_update(
                        index_elements=identity,
                        where=table.c.upstream_workspace == self.upstream_workspace,
                        set_={
                            "generation": table.c.generation + 1,
                            "state": "connecting",
                            "last_error": None,
                        },
                    )
                    .returning(table.c.generation)
                )
                generation = await connection.scalar(statement)
                if generation is not None:
                    await self._publish_health(connection, generation, "connecting")
                else:
                    conflict = await disable_conflict(
                        connection,
                        (self.writer.workspace_id, self.provider_instance),
                        self.upstream_workspace,
                    )
                    if conflict is not None:
                        retired, report = conflict
                        await self._publish_health(
                            connection, retired, report.state, report.summary
                        )
            if generation is not None:
                log_transition(self.provider_instance, "connecting")
                return generation
            if conflict is not None:
                log_transition(self.provider_instance, conflict[1].state)
            # Commit the source-specific diagnostic before retiring this worker.
            raise SourceIdentityError("foreign_workspace")

    async def ingest(
        self, envelope: domain.Envelope, generation: int, *, raw: bytes | None = None
    ) -> int:
        """Commit an ordered source event, retaining original wire bytes if supplied.

        Replay after uncertain acknowledgement returns the old cursor. A foreign
        workspace or missing replay identity raises ``SourceIdentityError``.

        Parameters
        ----------
        envelope : Envelope
            Validated observation with upstream stream and sequence.
        generation : int
            Token returned by begin_generation for this source worker.
        raw : bytes or None, optional
            Original validated wire bytes, when available.

        Returns
        -------
        int
            Workspace journal cursor for this observation.
        """
        with self.rejections.command(self._fence, "ingest"):
            self.require_initialized()
            self._fence.validate_envelope(envelope, generation)
            incoming = journal_writer.ValidatedEnvelope(
                envelope, raw, provider_instance=self.provider_instance
            )
            async with self.write_lock, self.engine.begin() as connection:
                result = await self.writer.ingest(connection, incoming, generation)
            if result.transition is not None:
                log_transition(self.provider_instance, result.transition)
            return result.cursor

    async def checkpoint(self, stream_id: str) -> int | None:
        """Read committed progress without a second mutable checkpoint store.

        Returns
        -------
        int or None
            Highest accepted sequence including skips, or None if unseen.

        Raises
        ------
        SourceIdentityError
            If a different workspace requests progress, even after disablement.
        RuntimeError
            If the store has not been initialized.
        """
        try:
            self.require_initialized()
            async with self.engine.connect() as connection:
                if (
                    not owns_collector(self.provider_instance)
                    and await self._fence.bound_generation(connection) is None
                ):
                    return None
                workspace = self.writer.workspace_id
                return await stream_checkpoint(
                    connection, workspace, self.provider_instance, stream_id
                )
        except (SourceIdentityError, RuntimeError) as error:
            error.add_note("operation=source.checkpoint")
            raise

    async def _require_current(
        self, connection: AsyncConnection, generation: int
    ) -> None:
        """Reject superseded workers before any allocation or publication.

        For example, a prior generation cannot overwrite a newer catalogue.
        """
        if owns_collector(self.provider_instance):
            row = await collector_row(connection, self.writer.workspace_id)
            current = row["generation"]
        else:
            source = await self._fence.bound_generation(connection, supplied=generation)
            current = source.writable if source else None
        require_generation(generation, current)

    async def reserve_catalogue_identities(
        self, page: observation.CataloguePage, generation: int
    ) -> observation.CataloguePage:
        """Reserve each family under the write lock, then translate its IDs.

        Returns
        -------
        CataloguePage
            For example, a remote child reuses its public parent reservation.
        """
        with self.rejections.command(self._fence, "publish"):
            self.require_initialized()
            page.require_workspace(self.upstream_workspace)
            sessions = []
            for session in page.sessions:
                ref = ExternalSessionRef(
                    self.provider_instance, self.upstream_workspace, session.id
                )
                async with self.write_lock, self.engine.begin() as connection:
                    await self._require_current(connection, generation)
                    ids = await self.registry.bind_family(
                        connection, ref, session.parent_session_id
                    )
                sessions.append(
                    dc.replace(
                        session,
                        id=ids.session_id,
                        parent_session_id=ids.parent_session_id,
                    )
                )
            return dc.replace(
                page, workspace_id=self.writer.workspace_id, sessions=sessions
            )

    async def catalogue(
        self, entry: domain.CatalogueEntry, generation: int
    ) -> int | None:
        """Verify both public IDs belong to this source before publication.

        Returns
        -------
        int or None
            For example, unchanged facts return no new cursor.

        Raises
        ------
        ValueError
            If either identity belongs to another provider or workspace.
        """
        with self.rejections.command(self._fence, "publish"):
            self.require_initialized()
            async with self.write_lock, self.engine.begin() as connection:
                await self._require_current(connection, generation)
                for public in (entry.session_id, entry.parent_session_id):
                    if public is None:
                        continue
                    owned = await connection.scalar(
                        sa.select(session_bindings.c.session_id).filter_by(
                            workspace_id=self.writer.workspace_id,
                            provider_instance=self.provider_instance,
                            upstream_workspace=self.upstream_workspace,
                            session_id=public,
                        )
                    )
                    if owned is None:
                        message = "Catalogue identity belongs to another source."
                        raise ValueError(message)
                return await self.writer.publish_catalogue(
                    connection, entry, (self.provider_instance, generation)
                )

    async def health(
        self, state: HealthState, generation: int, error: str | None = None
    ) -> HealthWrite:
        """Journal a fenced phase without changing the primary source's state.

        Returns
        -------
        HealthWrite
            For example, a late startup diagnostic cannot demote following.
        """
        with self.rejections.command(self._fence, "publish"):
            self.require_initialized()
            transaction = health_transaction(self.engine, state)
            async with self.write_lock, transaction as connection:
                if owns_collector(self.provider_instance):
                    return await self.writer.health(
                        connection, state, generation, error
                    )
                await self._require_current(connection, generation)
                identity = (self.writer.workspace_id, self.provider_instance)
                summary = error[:500] if error else None
                decision = await update_source(
                    connection, identity, HealthReport(state, summary)
                )
                if decision == "stale":
                    cursor = await connection.scalar(
                        sa.select(source_generations.c.last_event_id).filter_by(
                            workspace_id=identity[0], provider_instance=identity[1]
                        )
                    )
                    return HealthWrite(int(cursor or 0), is_written=False)
                result = await self._publish_health(
                    connection, generation, state, summary
                )
            if decision == "changed":
                log_transition(self.provider_instance, state)
            return result

    async def _publish_health(
        self,
        connection: AsyncConnection,
        generation: int,
        state: HealthState,
        summary: str | None = None,
    ) -> HealthWrite:
        """Publish an accepted phase alongside the current primary health.

        Returns
        -------
        HealthWrite
            For example, connecting establishes a quiet baseline before replay.
        """
        identity = (self.writer.workspace_id, self.provider_instance)
        event = journal_writer.JournalEvent(
            source="collector",
            provider_instance=self.provider_instance,
            event_type="health.changed",
            received_at=utc_timestamp(),
            payload={"state": state, "generation": generation, "error": summary},
        )
        cursor = await journal_writer.insert_event(connection, identity[0], event)
        await record_source_cursor(connection, identity, cursor)
        current = await collector_row(connection, self.writer.workspace_id)
        await journal_writer.finish_event(
            connection,
            cursor,
            {
                "state": current["state"],
                "generation": current["generation"],
                "lastError": current["last_error"],
                "lastReceivedAt": current["last_received_at"],
            },
        )
        return HealthWrite(cursor, is_written=True)
