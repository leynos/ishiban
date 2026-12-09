"""Public async API for the SQLite journal and materialized projections."""

import asyncio
import time
import typing as typ

import sqlalchemy as sa

from ishiban.runtime_evidence import is_stale_active_projection
from ishiban.storage import repository_default_store as defaults
from ishiban.storage.activity_cache import ActivityCache
from ishiban.storage.database import create_engine, initialize_schema, verify_schema
from ishiban.storage.journal_writer import ValidatedEnvelope
from ishiban.storage.projection_writer import load_session_projection
from ishiban.storage.projections import decode_catalogue_facts
from ishiban.storage.reader import read_cursor, read_detail, read_events, read_snapshot
from ishiban.storage.writer import JournalWriter

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.engine import URL
    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban.default_branch_cache import SharedDefaultBranchFact
    from ishiban.detail_pagination import TurnPageCursor
    from ishiban.domain import CatalogueEntry, Envelope
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.storage.health_phase import HealthWrite


class Store:
    """Persist one workspace's observation journal and current projections.

    Example
    -------
    store = Store("sqlite+aiosqlite:///ishiban.db", "workspace-1")
    await store.initialize()
    snapshot = await store.snapshot()
    await store.close()
    """

    def __init__(
        self,
        database_url: str | URL,
        workspace_id: str,
        *,
        wall_clock: cabc.Callable[[], float] = time.time,
    ) -> None:
        """Create a workspace-bound store without opening a connection."""
        self.workspace_id = workspace_id
        self._engine: AsyncEngine = create_engine(database_url)
        self._activity_cache = ActivityCache(database_url, workspace_id)
        self._writer = JournalWriter(workspace_id)
        self._write_lock = asyncio.Lock()
        self._wall_clock = wall_clock
        self._initialized = False

    async def initialize(self, *, migrate: bool = True) -> None:
        """Open with migrations, or verify the existing head for API readers.

        Example
        -------
        await store.initialize()
        assert (await store.snapshot())["cursor"] == 0
        """
        if self._initialized:
            return
        if migrate:
            await initialize_schema(self._engine)
            async with self._engine.begin() as connection:
                await connection.execute(
                    sa.text(
                        "INSERT OR IGNORE INTO collector_state "
                        "(workspace_id, generation, state, last_error, "
                        "last_received_at, last_event_id) "
                        "VALUES (:workspace_id, 0, 'stopped', NULL, NULL, 0)"
                    ),
                    {"workspace_id": self.workspace_id},
                )
        else:
            await verify_schema(self._engine)
        await self._activity_cache.initialize()
        self._initialized = True

    async def close(self) -> None:
        """Dispose connections while leaving every committed row intact.

        Example
        -------
        await store.close()
        """
        await self._activity_cache.close()
        await self._engine.dispose()
        self._initialized = False

    async def begin_generation(self) -> int:
        """Persist ``connecting`` health and return the next local generation.

        Example
        -------
        generation = await store.begin_generation()
        assert (await store.snapshot())["collector"]["generation"] == generation

        Returns
        -------
        int
            The persisted local collector generation.
        """
        self._require_initialized()
        async with self._write_lock, self._engine.begin() as connection:
            return await self._writer.begin_generation(connection)

    async def ingest(
        self,
        envelope: Envelope,
        generation: int,
        *,
        raw: bytes | None = None,
    ) -> int:
        """Commit one validated event and return its durable local cursor.

        Duplicate ``(streamId, sequence)`` pairs return their original cursor.
        Example
        -------
        cursor = await store.ingest(envelope, generation=1)
        assert (await store.events(after=cursor - 1))[0]["cursor"] == cursor

        Pass the validated source line as ``raw`` to preserve unknown v1 fields.

        Returns
        -------
        int
            The event's original or newly assigned local cursor.

        Raises
        ------
        ValueError
            If the event names a different workspace.
        """
        self._require_initialized()
        if envelope.workspace_id != self.workspace_id:
            raise ValueError
        async with self._write_lock, self._engine.begin() as connection:
            return await self._writer.ingest(
                connection, ValidatedEnvelope(envelope, raw), generation
            )

    async def reconcile_stale_observation(
        self,
        envelope: Envelope,
        generation: int,
        *,
        expected_activity_event_id: int,
    ) -> int | None:
        """Atomically commit a targeted persisted observation if still stale.

        For example, if the live observer already delivered fresh persisted
        evidence while a targeted read was in flight, this returns ``None``
        without overwriting the newer state.

        Returns
        -------
        int or None
            The new local journal cursor, or ``None`` if no longer stale.

        Raises
        ------
        ValueError
            If the envelope names a different workspace or lacks persisted data.
        """
        self._require_initialized()
        observed = envelope.session
        if envelope.workspace_id != self.workspace_id or observed is None:
            raise ValueError
        if observed.source != "persisted":
            raise ValueError
        async with self._write_lock, self._engine.begin() as connection:
            previous = await load_session_projection(
                connection, self.workspace_id, observed.session_id
            )
            if not is_stale_active_projection(
                previous,
                generation=generation,
                expected_activity_event_id=expected_activity_event_id,
            ):
                return None
            return await self._writer.ingest(
                connection, ValidatedEnvelope(envelope, None), generation
            )

    async def catalogue(self, entry: CatalogueEntry, generation: int) -> int | None:
        """Commit changed catalogue metadata, or return ``None`` for no change.

        Example
        -------
        cursor = await store.catalogue(entry, generation=1)
        assert cursor is None or cursor > 0

        Returns
        -------
        int or None
            The new cursor, or ``None`` if no public field changed.
        """
        self._require_initialized()
        async with self._write_lock, self._engine.begin() as connection:
            return await self._writer.catalogue(connection, entry, generation)

    async def native_provenance(self, entry: CatalogueEntry, generation: int) -> bool:
        """Commit native provenance while retaining newer observer metadata.

        The collector checks the sweeper's catalogue revision before this
        call. Storage checks generation and current nonremoved metadata but
        does not own the in-memory catalogue revision fence.

        Returns
        -------
        bool
            Whether a current nonremoved session accepted the update.
        """
        self._require_initialized()
        async with self._write_lock, self._engine.begin() as connection:
            return await self._writer.native_provenance(connection, entry, generation)

    async def health(
        self, state: str, generation: int, error: str | None = None
    ) -> HealthWrite:
        """Persist collector health and report whether the write landed.

        A stale captured phase in the same generation is discarded whole, so
        ``is_written`` is ``False`` for it. For example,
        ``(await store.health("disconnected", 1)).cursor`` is its cursor.

        Returns
        -------
        HealthWrite
            The cursor the write left, and whether the state actually landed.
        """
        self._require_initialized()
        async with self._write_lock, self._engine.begin() as connection:
            return await self._writer.health(connection, state, generation, error)

    async def snapshot(self) -> dict[str, object]:
        """Read the cursor and all projections in one SQLite read transaction.

        Example
        -------
        snapshot = await store.snapshot()
        assert snapshot["workspaceId"] == store.workspace_id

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

        Example
        -------
        cursor = await store.current_cursor()
        assert cursor >= 0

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

        For example, a newly opened browser retains a lazily collected failure.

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

        For example, SSE and snapshots restore the same failed latest turn.

        Returns
        -------
        list[dict[str, object]]
            Views preserving each projection's metadata and event revision.
        """
        self._require_initialized()
        return await self._activity_cache.merge(projections)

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
        if previous is None or previous.get("state") != "unknown":
            return None
        if previous.get("lastActivityEventId", 0) != projection.get(
            "lastActivityEventId", 0
        ):
            return None
        await self._activity_cache.remember({
            **projection,
            "lastEventId": previous["lastEventId"],
        })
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
            self._engine, wall_clock=self._wall_clock
        )

    async def remember_repository_defaults(
        self, values: dict[str, SharedDefaultBranchFact]
    ) -> None:
        """Upsert shared default branches and prune expired or excess rows."""
        if not values:
            return
        self._require_initialized()
        await defaults.write_repository_defaults(
            self._engine, self._write_lock, values, wall_clock=self._wall_clock
        )

    async def detail(
        self, session_id: str, after: TurnPageCursor | None = None
    ) -> dict[str, object] | None:
        """Return one projection, at most 100 turns and 30 recent events.

        Example
        -------
        detail = await store.detail("session-1")
        assert detail is None or "session" in detail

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

        Example
        -------
        batch = await store.events(after=0, limit=100)
        assert all(event["cursor"] > 0 for event in batch)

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
            raise RuntimeError
