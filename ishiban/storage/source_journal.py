"""Apply observations under the shared workspace lock.

Store.journal binds one source to JournalWriter. Disabled workers cannot write,
but the original source can still read its durable checkpoint.
"""

import dataclasses as dc
import typing as typ

import sqlalchemy as sa

from ishiban.observation_journal import SourceIdentityError
from ishiban.session_registry import ExternalSessionRef
from ishiban.source_health import (
    HealthReport,
    HealthState,
    HealthWrite,
    conflict_report,
)
from ishiban.source_policy import owns_collector
from ishiban.storage import journal_writer
from ishiban.storage.database import health_transaction
from ishiban.storage.health_queries import (
    require_attachment,
    require_collector,
)
from ishiban.storage.models import session_bindings, source_generations
from ishiban.storage.replay import stream_checkpoint
from ishiban.storage.source_fence import (
    SourceFence,
    SourceRejections,
    require_generation,
)
from ishiban.storage.source_health import (
    HealthTransition,
    disable_conflict,
    publish_health,
    start_source_generation,
    update_source,
)

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban import domain, observation
    from ishiban.storage.session_registry import StoredSessionRegistry
    from ishiban.storage.writer import JournalWriter


type TransitionReporter = cabc.Callable[[str, HealthState], None]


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
    report_transition: TransitionReporter = dc.field(kw_only=True)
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
                generation, transition = await self._start_peer(connection)
            if transition is not None:
                self.report_transition(self.provider_instance, transition)
            if generation is None:
                raise SourceIdentityError("foreign_workspace")
            return generation

    async def _start_peer(
        self, connection: AsyncConnection
    ) -> tuple[int | None, HealthState | None]:
        """Return the worker token and the phase to report after commit.

        Returns
        -------
        tuple
            A first conflict publishes disabled without granting a token.
            Further conflicts yield neither a token nor a transition.
        """
        identity = (self.writer.workspace_id, self.provider_instance)
        generation = await start_source_generation(
            connection, identity, self.upstream_workspace
        )
        if generation is not None:
            await publish_health(
                connection, identity, generation, HealthReport("connecting")
            )
            return generation, "connecting"
        attachment = await require_attachment(connection, identity)
        conflict = conflict_report(
            attachment.upstream_workspace,
            self.upstream_workspace,
            attachment.state,
        )
        if conflict is None:
            return None, None
        retired = await disable_conflict(connection, identity, conflict)
        await publish_health(connection, identity, retired, conflict)
        return None, conflict.state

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
                self.report_transition(self.provider_instance, result.transition)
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
            row = await require_collector(connection, self.writer.workspace_id)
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
                result, decision = await self._write_peer_health(
                    connection,
                    generation,
                    HealthReport(state, error[:500] if error else None),
                )
            if decision is HealthTransition.CHANGED:
                self.report_transition(self.provider_instance, state)
            return result

    async def _write_peer_health(
        self, connection: AsyncConnection, generation: int, report: HealthReport
    ) -> tuple[HealthWrite, HealthTransition]:
        """Apply a fenced peer write and return its decision to the transaction owner.

        Returns
        -------
        tuple
            For example, a repeated phase can publish a new diagnostic
            without announcing a change of phase.
        """
        identity = (self.writer.workspace_id, self.provider_instance)
        decision = await update_source(connection, identity, report)
        if decision is HealthTransition.STALE:
            current = await connection.execute(
                sa.select(
                    source_generations.c.last_event_id, source_generations.c.state
                ).filter_by(workspace_id=identity[0], provider_instance=identity[1])
            )
            cursor, state = current.one()
            return HealthWrite.stale(int(cursor or 0), state, report.state), decision
        result = await publish_health(connection, identity, generation, report)
        return result, decision
