"""Share one engine, write lock and journal counters across SourceJournal handles."""

import asyncio
import functools
import time
import typing as typ

from ishiban.diagnostics import report_source_transition
from ishiban.domain import needs_activity
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage import enrichment_writer
from ishiban.storage import repository_default_store as defaults
from ishiban.storage.activity_cache import ActivityCache
from ishiban.storage.annotations import TaskAnnotationsStore
from ishiban.storage.database import (
    create_engine,
    health_transaction,
    initialize_schema,
    seed_collector_state,
    verify_schema,
)
from ishiban.storage.projection_evidence import projection_enrichment_fence
from ishiban.storage.projection_writer import load_session_projection
from ishiban.storage.projections import decode_catalogue_facts
from ishiban.storage.reader import (
    TurnEvidenceScope,
    read_cursor,
    read_detail,
    read_events,
    read_snapshot,
    read_turn_evidence,
)
from ishiban.storage.session_registry import StoredSessionRegistry, new_public_id
from ishiban.storage.source_fence import SourceRejections, read_generation
from ishiban.storage.source_journal import SourceJournal, TransitionReporter
from ishiban.storage.writer import JournalWriter

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.engine import URL
    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban.default_branch_cache import SharedDefaultBranchFact
    from ishiban.detail_pagination import TurnPageCursor
    from ishiban.domain import CatalogueEntry, Envelope, NativeUpdate
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.session_registry import SessionIdFactory
    from ishiban.source_health import HealthState, HealthWrite


class Store:
    """Persist one workspace's observation journal and current projections."""

    def __init__(
        self,
        database_url: str | URL,
        workspace_id: str,
        *,
        wall_clock: cabc.Callable[[], float] = time.time,
        new_session_id: SessionIdFactory = new_public_id,
    ) -> None:
        """Create a workspace-bound store without opening a connection."""
        self.workspace_id = workspace_id
        self._engine: AsyncEngine = create_engine(database_url)
        self._activity_cache = ActivityCache(database_url, workspace_id)
        self.annotations = TaskAnnotationsStore(
            database_url, workspace_id, wall_clock=wall_clock
        )
        self._writer = JournalWriter(workspace_id, new_session_id)
        self._write_lock = asyncio.Lock()
        self._source_rejections = SourceRejections()
        self.registry = StoredSessionRegistry(
            workspace_id, self._engine, self._write_lock, new_session_id
        )
        self.wall_clock: typ.Final = wall_clock
        self.current_generation = functools.partial(
            read_generation, self._engine, self._require_initialized, workspace_id
        )
        self._initialized = False
        self.enrichment = enrichment_writer.StoreEnrichment(
            engine=self._engine,
            write_lock=self._write_lock,
            writer=self._writer,
            require_initialized=self._require_initialized,
        )
        self.reconcile_stale_observation = functools.partial(
            enrichment_writer.reconcile_stale_observation, self.enrichment
        )

    async def initialize(self, *, migrate: bool = True) -> None:
        """Migrate on startup, or verify only with initialize(migrate=False)."""
        if self._initialized:
            return
        if migrate:
            await initialize_schema(self._engine)
            await seed_collector_state(self._engine, self.workspace_id)
        else:
            await verify_schema(self._engine)
        await self._activity_cache.initialize()
        await self.annotations.initialize()
        self._initialized = True

    async def close(self) -> None:
        """Dispose connections while leaving every committed row intact."""
        await self.annotations.close()
        await self._activity_cache.close()
        await self._engine.dispose()
        self._initialized = False

    def journal(
        self,
        provider_instance: str,
        *,
        upstream_workspace: str | None = None,
        rejections: SourceRejections | None = None,
        report_transition: TransitionReporter = report_source_transition,
    ) -> SourceJournal:
        """Scope replay and fencing to a durable instance such as 'local-one'.

        The workspace and rejection sink default to the store's own. The
        reporter receives committed peer transitions, never provider text.

        Returns
        -------
        SourceJournal
            A handle sharing this workspace's lock, connection pool and cursor.
        """
        return SourceJournal(
            provider_instance,
            self.workspace_id if upstream_workspace is None else upstream_workspace,
            self._engine,
            self._write_lock,
            self._writer,
            self.registry,
            self._require_initialized,
            self.begin_generation,
            rejections or self._source_rejections,
            report_transition=report_transition,
        )

    async def begin_generation(self) -> int:
        """Persist ``connecting`` health and return the next local generation.

        For example, ``await store.begin_generation()`` advances the collector
        generation visible in the next snapshot.


        Returns
        -------
        int
            The persisted local generation, for example one on first start.
        """
        self._require_initialized()
        guard = self._activity_cache.generation_guard()
        async with self._write_lock, guard, self._engine.begin() as connection:
            return await self._writer.begin_generation(connection)

    async def ingest(
        self, envelope: Envelope, generation: int, *, raw: bytes | None = None
    ) -> int:
        """Commit one validated event and return its durable local cursor.

        For example, a retry of the same Lody sequence returns its old cursor.

        Returns
        -------
        int
            The original or new workspace cursor.
        """
        return await self.journal(LEGACY_PROVIDER).ingest(envelope, generation, raw=raw)

    async def catalogue(self, entry: CatalogueEntry, generation: int) -> int | None:
        """Commit changed catalogue metadata, or return ``None`` for no change.

        For example, ``await store.catalogue(entry, 1)`` returns ``None`` when
        the public catalogue fields have not changed.

        Returns
        -------
        int or None
            The new cursor, or ``None`` if no public field changed.
        """
        self._require_initialized()
        async with self._write_lock, self._engine.begin() as connection:
            return await self._writer.catalogue(connection, entry, generation)

    async def native_provenance(self, update: NativeUpdate, generation: int) -> bool:
        """Commit native provenance while retaining newer observer metadata.

        Returns
        -------
        bool
            Whether a current nonremoved session accepted the update.
        """
        self._require_initialized()
        async with self._write_lock, self._engine.begin() as connection:
            result = await self._writer.native_provenance(
                connection, update, generation
            )
            return result is not None

    async def health(
        self, state: HealthState, generation: int, error: str | None = None
    ) -> HealthWrite:
        """Persist health, discarding stale phases in the same generation.

        For example, ``(await store.health("stopped", 1)).cursor`` is its cursor.

        Returns
        -------
        HealthWrite
            The cursor the write left, and whether the state actually landed.
        """
        self._require_initialized()
        transaction = health_transaction(self._engine, state)
        async with self._write_lock, transaction as connection:
            return await self._writer.health(connection, state, generation, error)

    async def snapshot(self) -> dict[str, object]:
        """Read the cursor and all projections in one SQLite read transaction.

        For example, ``(await store.snapshot())["workspaceId"]`` identifies the store.

        Returns
        -------
        dict[str, object]
            The cursor-consistent workspace snapshot.
        """
        self._require_initialized()
        async with self._engine.connect() as connection, connection.begin():
            return await read_snapshot(connection, self.workspace_id)

    async def current_cursor(self) -> int:
        """Read the workspace's latest journal cursor without loading projections.

        For example, a new store has cursor zero.

        Returns
        -------
        int
            The maximum local journal ID for this workspace, or zero when empty.
        """
        self._require_initialized()
        async with self._engine.connect() as connection, connection.begin():
            return await read_cursor(connection, self.workspace_id)

    async def session_projection(self, session_id: str) -> dict[str, object] | None:
        """Read one projection without transcript or historical turn queries.

        For example, ``await store.session_projection("s1")`` supports lazy activity.

        Returns
        -------
        dict[str, object] or None
            The workspace-bound current projection, if it exists.
        """
        self._require_initialized()
        async with self._engine.connect() as connection, connection.begin():
            return await load_session_projection(
                connection, self.workspace_id, session_id
            )

    async def turn_evidence(
        self, session_id: str, revision: int, turn_ids: frozenset[str]
    ) -> tuple[dict[str, dict[str, object]], list[str]]:
        """Read bounded historical turn facts for exact selected author IDs.

        Returns
        -------
        tuple[dict[str, dict[str, object]], list[str]]
            Matching public turn facts and ambiguous IDs, without message text.
        """
        self._require_initialized()
        scope = TurnEvidenceScope(self.workspace_id, session_id, revision)
        async with self._engine.connect() as connection, connection.begin():
            return await read_turn_evidence(connection, scope, turn_ids)

    async def catalogue_facts(self, session_id: str) -> PersistedCatalogueFacts | None:
        """Read one session's persisted catalogue facts in domain form.

        The storage adapter owns projection keys, so collector commands never
        depend on the persisted camel-case shape.

        Returns
        -------
        PersistedCatalogueFacts or None
            Decoded facts, or ``None`` when the session has no projection.
        """
        projection = await self.session_projection(session_id)
        if projection is None:
            return None
        return decode_catalogue_facts(projection)

    async def activity_snapshot(self) -> dict[str, object]:
        """Restore cached runtime facts on the current journal snapshot.

        Returns
        -------
        dict[str, object]
            Current metadata and cursor with explicitly labelled cached activity.
        """
        snapshot = await self.snapshot()
        # read_snapshot constructs this list; its public type also has other fields.
        sessions = typ.cast("list[dict[str, object]]", snapshot["sessions"])
        snapshot["sessions"] = await self.restore_activity(sessions)
        return snapshot

    async def restore_activity(
        self, projections: list[dict[str, object]]
    ) -> list[dict[str, object]]:
        """Overlay runtime cache entries without rewriting journal projections.

        Returns
        -------
        list[dict[str, object]]
            Views preserving each projection's metadata and event revision.
        """
        self._require_initialized()
        return await self._activity_cache.merge(projections, journal=self._engine)

    async def remember_activity(
        self, projection: dict[str, object]
    ) -> dict[str, object] | None:
        """Persist a matching lazy read in the sidecar and return its current view.

        For example, metadata replay can advance while new execution rejects a read.

        Returns
        -------
        dict[str, object] or None
            Restored activity, or None when execution or identity has moved on.
        """
        session_id = str(projection["sessionId"])
        previous = await self.session_projection(session_id)
        if previous is None or not needs_activity(previous.get("state")):
            return None
        if projection_enrichment_fence(previous) != projection_enrichment_fence(
            projection
        ):
            return None
        legacy = (
            None if "providerInstance" in previous else self.journal(LEGACY_PROVIDER)
        )
        if not await self._activity_cache.remember(
            {**projection, "lastEventId": previous["lastEventId"]}, legacy=legacy
        ):
            return None
        current = await self.session_projection(session_id)
        if current is None:
            return None
        restored = (await self.restore_activity([current]))[0]
        return restored if restored.get("activitySource") == "lazy" else None

    async def repository_defaults(self) -> dict[str, SharedDefaultBranchFact]:
        """Return unexpired shared default branches for PR enrichment.

        Returns
        -------
        dict[str, SharedDefaultBranchFact]
            Branch facts by ``owner/repo``.
        """
        self._require_initialized()
        return await defaults.read_repository_defaults(
            self._engine, wall_clock=self.wall_clock
        )

    async def remember_repository_defaults(
        self, values: dict[str, SharedDefaultBranchFact]
    ) -> None:
        """Upsert shared default branches and prune expired or excess rows."""
        if not values:
            return
        self._require_initialized()
        await defaults.write_repository_defaults(
            self._engine, self._write_lock, values, wall_clock=self.wall_clock
        )

    async def detail(
        self, session_id: str, after: TurnPageCursor | None = None
    ) -> dict[str, object] | None:
        """Return one projection, at most 100 turns and 30 recent events.

        Returns
        -------
        dict[str, object] or None
            The session record, turn page and recent events, if found.
        """
        self._require_initialized()
        async with self._engine.connect() as connection, connection.begin():
            return await read_detail(connection, self.workspace_id, session_id, after)

    async def events(self, after: int, limit: int = 100) -> list[dict[str, object]]:
        """Read a bounded batch of committed journal rows after ``after``.

        For example, ``await store.events(after=0, limit=100)`` returns only
        committed records after cursor zero.

        Returns
        -------
        list[dict[str, object]]
            Up to 500 committed event payloads in cursor order.
        """
        self._require_initialized()
        if limit <= 0:
            return []
        bounded_limit = min(limit, 500)
        async with self._engine.connect() as connection, connection.begin():
            return await read_events(
                connection, self.workspace_id, after, bounded_limit
            )

    def _require_initialized(self) -> None:
        """Fail clearly if an operation precedes schema initialization.

        Raises
        ------
        RuntimeError
            If ``initialize`` has not completed successfully.
        """
        if not self._initialized:
            message = "Store schema is not initialized."
            raise RuntimeError(message)
