"""Apply one provider's observations under the shared workspace write lock.

Store.journal constructs this ObservationJournal adapter. It pairs a provider
with each journal_writer.ValidatedEnvelope and delegates atomic projection to
writer.JournalWriter. Checkpoint reads combine the event and skipped snapshot
receipt tables declared in storage.models.
"""

import dataclasses as dc
import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban.observation_journal import SourceIdentityError
from ishiban.source_policy import owns_collector
from ishiban.storage.journal_writer import ValidatedEnvelope
from ishiban.storage.models import (
    collector_state,
    session_bindings,
    skipped_stream_events,
    source_events,
    source_generations,
)
from ishiban.storage.source_fence import SourceFence, SourceRejections

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban import domain
    from ishiban.storage.writer import JournalWriter

    type InitializationCheck = cabc.Callable[[], None]


@dc.dataclass(frozen=True, slots=True)
class SourceJournal:
    """Bind a journal handle to one durable provider instance."""

    provider_instance: str
    upstream_workspace: str
    engine: AsyncEngine
    write_lock: asyncio.Lock
    writer: JournalWriter
    require_initialized: InitializationCheck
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
        """Capture the owning source generation before reading its session.

        Returns
        -------
        int or None
            For example, an unconnected source cannot authorize a sweep.
        """
        self.require_initialized()
        async with self.engine.connect() as connection:
            if owns_collector(self.provider_instance):
                return await connection.scalar(
                    sa.select(collector_state.c.generation).where(
                        collector_state.c.workspace_id == self.writer.workspace_id
                    )
                )
            return await self._fence.bound_generation(connection)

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
                if await self._fence.bound_generation(connection) != generation:
                    return None
                return await self.writer.native_provenance(
                    connection,
                    update,
                    generation,
                    provider_instance=self.provider_instance,
                )

    async def begin_generation(self) -> int:
        """Fence older workers of this source, even after a process restart.

        For example, two new sources each start at generation one.

        Returns
        -------
        int
            The generation to pass to ingest.

        Raises
        ------
        SourceIdentityError
            If a different upstream workspace already owns this instance.
        """
        with self.rejections.command(self._fence, "begin_generation"):
            self.require_initialized()
            if owns_collector(self.provider_instance):
                return await self.begin_legacy()
            async with self.write_lock, self.engine.begin() as connection:
                table = source_generations
                statement = (
                    sqlite_insert(table)
                    .values(
                        workspace_id=self.writer.workspace_id,
                        provider_instance=self.provider_instance,
                        upstream_workspace=self.upstream_workspace,
                        generation=1,
                    )
                    .on_conflict_do_update(
                        index_elements=[
                            table.c.workspace_id,
                            table.c.provider_instance,
                        ],
                        set_={"generation": table.c.generation + 1},
                        where=table.c.upstream_workspace == self.upstream_workspace,
                    )
                    .returning(table.c.generation)
                )
                # Pin or advance in a single statement. A conflicting workspace
                # cannot satisfy the update predicate or receive a generation.
                generation = (await connection.execute(statement)).scalar_one_or_none()
                if generation is None:
                    raise SourceIdentityError("foreign_workspace")
                return int(generation)

    async def ingest(
        self, envelope: domain.Envelope, generation: int, *, raw: bytes | None = None
    ) -> int:
        """Commit an ordered source event, retaining original wire bytes if supplied.

        For example, replay after uncertain acknowledgement returns the old cursor.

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

        Raises
        ------
        SourceIdentityError
            If the event is foreign or lacks a replay identity.
        """
        with self.rejections.command(self._fence, "ingest"):
            self.require_initialized()
            if envelope.workspace_id != self.upstream_workspace:
                raise SourceIdentityError("foreign_workspace", supplied=generation)
            if not envelope.stream_id:
                raise SourceIdentityError("missing_identity", supplied=generation)
            incoming = ValidatedEnvelope(
                envelope, raw, provider_instance=self.provider_instance
            )
            async with self.write_lock, self.engine.begin() as connection:
                return await self.writer.ingest(connection, incoming, generation)

    async def checkpoint(self, stream_id: str) -> int | None:
        """Read committed progress without a second mutable checkpoint store.

        For example, a skipped snapshot can advance a source from 2 to 3
        while its last published workspace cursor remains unchanged.

        Parameters
        ----------
        stream_id : str
            Upstream stream identifier within this provider.

        Returns
        -------
        int or None
            Highest accepted sequence, or None for an unseen stream, including
            before the provider first connects.

        Raises
        ------
        ValueError
            If the provider is bound to a different upstream workspace.
        RuntimeError
            If the journal store is uninitialized.
        """
        try:
            self.require_initialized()
            return await self._checkpoint(stream_id)
        except (ValueError, RuntimeError) as error:
            error.add_note("operation=source.checkpoint")
            raise

    async def _checkpoint(self, stream_id: str) -> int | None:
        """Read progress only after verifying the handle's durable identity.

        Returns
        -------
        int or None
            For example, a stream with no accepted events has no position.
        """
        positions = sa.union_all(
            *(
                sa.select(sa.func.max(table.c.sequence).label("position")).where(
                    table.c.workspace_id == self.writer.workspace_id,
                    table.c.provider_instance == self.provider_instance,
                    table.c.stream_id == stream_id,
                )
                for table in (source_events, skipped_stream_events)
            )
        ).subquery()
        async with self.engine.connect() as connection:
            if (
                not owns_collector(self.provider_instance)
                and await self._fence.bound_generation(connection) is None
            ):
                return None
            value = await connection.scalar(
                sa.select(sa.func.max(positions.c.position))
            )
        return None if value is None else int(value)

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
        with self.rejections.command(self._fence, "catalogue"):
            self.require_initialized()
            async with self.write_lock, self.engine.begin() as connection:
                if await self._fence.bound_generation(connection) != generation:
                    raise ValueError
                expected = {entry.session_id}
                if entry.parent_session_id is not None:
                    expected.add(entry.parent_session_id)
                query = (
                    sa
                    .select(session_bindings.c.session_id)
                    .filter_by(
                        workspace_id=self.writer.workspace_id,
                        provider_instance=self.provider_instance,
                        upstream_workspace=self.upstream_workspace,
                    )
                    .where(session_bindings.c.session_id.in_(expected))
                )
                if set(await connection.scalars(query)) != expected:
                    raise ValueError
                return await self.writer.publish_catalogue(
                    connection, entry, (self.provider_instance, generation)
                )
