"""Persist lazy session runtime in the activity sidecar outside the journal.

``ActivityCache`` extends ``SidecarDatabase`` from
``ishiban/storage/database.py``, which owns its sidecar engine setup,
initialization guard and bounded SQLite lock retries. For example, cached
runtime observations reload without replaying or mutating the journal.
"""

import asyncio
import contextlib
import logging
import time
import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban.diagnostics import identity_tag
from ishiban.protocol import SESSION_STATES
from ishiban.storage.activity_projection import (
    RUNTIME_FIELDS as RUNTIME_FIELDS,
)
from ishiban.storage.activity_projection import (
    _cache_candidate_session_id,
    _merge_projection,
    _runtime_json,
)
from ishiban.storage.database import SidecarDatabase, SidecarRetryDiagnostics
from ishiban.storage.models import source_generations

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.storage.source_journal import SourceJournal

LOGGER = logging.getLogger(__name__)
MAX_ROWS_PER_WORKSPACE = 10_000

_METADATA = sa.MetaData()
_KNOWN_STATES = SESSION_STATES - {"unknown"}
_RUNTIME_CACHE = sa.Table(
    "activity_runtime_cache",
    _METADATA,
    sa.Column("workspace_id", sa.String, primary_key=True),
    sa.Column("session_id", sa.String, primary_key=True),
    sa.Column("base_revision", sa.BigInteger, nullable=False),
    sa.Column("runtime_json", sa.Text, nullable=False),
    sa.Column("saved_at_ns", sa.BigInteger, nullable=False),
)


def _projection_revision(projection: dict[str, object]) -> int:
    """Parse the original durable projection revision.

    Returns
    -------
    int
        Non-negative journal revision used to reject stale cache writes.

    Raises
    ------
    TypeError
        If the projection revision has an invalid type.
    ValueError
        If the projection revision is negative.
    """
    value = projection.get("lastEventId")
    match value:
        case bool():
            raise TypeError
        case int() if value < 0:
            raise ValueError
        case int():
            return value
        case str() if value.isdecimal():
            return int(value)
        case _:
            raise TypeError


def _cache_values(projection: dict[str, object]) -> tuple[str, int, str]:
    """Validate the identity and known runtime before preparing a sidecar write.

    For example, an unknown source state is rejected before opening a transaction.

    Returns
    -------
    tuple[str, int, str]
        Validated identity, durable revision and encoded runtime fields.
    """
    session_id = _required_session_id(projection)
    _require_known_state(projection)
    return session_id, _projection_revision(projection), _runtime_json(projection)


def _required_session_id(projection: dict[str, object]) -> str:
    """Require a nonempty sidecar key; for example, reject a missing ID.

    Returns
    -------
    str
        The validated session identity.

    Raises
    ------
    TypeError
        If the identity is not a string.
    ValueError
        If the identity is empty.
    """
    session_id = projection.get("sessionId")
    if not isinstance(session_id, str):
        raise TypeError
    if not session_id:
        raise ValueError
    return session_id


def _require_known_state(projection: dict[str, object]) -> None:
    """Restrict sidecar writes to concrete runtime outcomes.

    Raises
    ------
    TypeError
        If the state is not a string.
    ValueError
        If the state is not a known runtime outcome.
    """
    state = projection.get("state")
    if not isinstance(state, str):
        raise TypeError
    if state not in _KNOWN_STATES:
        raise ValueError


def _activity_upsert(workspace_id: str, projection: dict[str, object]) -> sa.Insert:
    """Order sidecar saves by both durable revision and captured generation.

    Returns
    -------
    Insert
        For example, a first tagged save can replace an untagged legacy row.
    """
    session_id, base_revision, encoded_runtime = _cache_values(projection)
    statement = sqlite_insert(_RUNTIME_CACHE).values(
        workspace_id=workspace_id,
        session_id=session_id,
        base_revision=base_revision,
        runtime_json=encoded_runtime,
        saved_at_ns=time.time_ns(),
    )
    excluded = statement.excluded
    can_replace = _RUNTIME_CACHE.c.base_revision <= excluded.base_revision
    # A delayed old-generation save must not evict a newer result, even
    # when both requests saw the same durable session revision.
    stored = _RUNTIME_CACHE.c.runtime_json
    previous = sa.case(
        (
            sa.func.json_valid(stored),
            sa.func.json_extract(stored, "$._sourceGeneration"),
        ),
        else_=0,
    )
    incoming = sa.func.json_extract(excluded.runtime_json, "$._sourceGeneration")
    can_replace = sa.and_(
        can_replace, sa.func.coalesce(previous, 0) <= sa.func.coalesce(incoming, 0)
    )
    return statement.on_conflict_do_update(
        index_elements=[
            _RUNTIME_CACHE.c.workspace_id,
            _RUNTIME_CACHE.c.session_id,
        ],
        set_={
            "base_revision": excluded.base_revision,
            "runtime_json": excluded.runtime_json,
            "saved_at_ns": excluded.saved_at_ns,
        },
        where=can_replace,
    )


class ActivityCache(SidecarDatabase):
    """Store runtime observations in a bounded, workspace-scoped SQLite sidecar.

    For example, an unknown collector projection can recover a cached failed
    turn without changing its title or durable journal revision.
    """

    def __init__(
        self,
        journal_database_url: str | sa.URL,
        workspace_id: str,
        *,
        retry_diagnostics: SidecarRetryDiagnostics | None = None,
    ) -> None:
        """Create an unopened sidecar engine for one journal and workspace.

        Parameters
        ----------
        journal_database_url : str or sqlalchemy.engine.URL
            Original async SQLite journal URL used to derive the sidecar path.
        workspace_id : str
            Workspace partition key stored with every runtime projection.
        retry_diagnostics : SidecarRetryDiagnostics or None, optional
            Owned retry counter recorder; a new recorder is created when omitted.
        """
        super().__init__(
            journal_database_url,
            workspace_id,
            suffix=".activity.sqlite3",
            table=_RUNTIME_CACHE,
        )
        if retry_diagnostics is not None:
            self.retry_diagnostics = retry_diagnostics
        # Private in-memory engines share one connection, so SQLite cannot
        # serialize two transactions opened on that same connection.
        self._memory_lock = (
            asyncio.Lock()
            if self._engine.url.database in {None, "", ":memory:"}
            else contextlib.nullcontext()
        )

    def generation_guard(self) -> contextlib.AbstractAsyncContextManager[object]:
        """Exclude activity saves until the collector commits its new generation.

        Returns
        -------
        contextlib.AbstractAsyncContextManager
            For example, a collector waits behind an API save that has already
            checked the old generation. No sidecar rows change on restart.
        """
        self._require_initialized()
        if isinstance(self._memory_lock, asyncio.Lock):
            return self._memory_lock
        return self._engine.execution_options(reserve_writer=True).begin()

    async def remember(
        self, projection: dict[str, object], *, legacy: SourceJournal | None = None
    ) -> bool:
        """Upsert runtime evidence unless a newer durable revision is cached.

        For example, a delayed revision 7 observation cannot replace cached
        runtime for revision 8.

        Invalid identities, states and revisions fail before the SQL transaction.

        Returns
        -------
        bool
            Whether the save was accepted under the current generation.
        """
        self._require_initialized()
        upsert = _activity_upsert(self.workspace_id, projection)
        async with self._memory_lock, self._engine.begin() as connection:
            result = await connection.execute(upsert)
            if not result.rowcount:
                # The cache revision includes the source generation as well
                # as the durable journal position.
                LOGGER.debug(
                    "operation=activity_cache.remember "
                    "category=stale_revision session_tag=%s",
                    identity_tag(str(projection["sessionId"])),
                )
                return False
            await self._prune_workspace(connection)
            if legacy is None or "_sourceGeneration" not in projection:
                return True
            # The upsert has acquired the sidecar's SQLite write lock. Check
            # after that wait, before this legacy result can become last-known.
            if await legacy.current_generation() != projection["_sourceGeneration"]:
                await connection.rollback()
                LOGGER.debug(
                    "operation=activity_cache.remember "
                    "category=stale_generation session_tag=%s",
                    identity_tag(str(projection["sessionId"])),
                )
                return False
            return True

    async def merge(
        self,
        projections: list[dict[str, object]],
        *,
        journal: AsyncEngine | None = None,
    ) -> list[dict[str, object]]:
        """Overlay cached runtime only onto eligible unknown projections.

        For example, a removed session, known state, or newer activity event
        keeps its current projection unchanged.

        Returns
        -------
        list of dict of str to object
            Copies of the input projections with eligible runtime restored.
        """
        self._require_initialized()
        eligible = {
            session_id
            for projection in projections
            if (session_id := _cache_candidate_session_id(projection)) is not None
        }
        if not eligible:
            return [dict(projection) for projection in projections]
        cached = await self._read_workspace_cache(eligible)
        generations: dict[str, int] = {}
        if journal is not None and any(
            "providerInstance" in row for row in projections
        ):
            generations = await self._source_generations(journal)
        merged: list[dict[str, object]] = []
        for projection in projections:
            session_id = projection.get("sessionId")
            cached_record = (
                cached.get(session_id) if isinstance(session_id, str) else None
            )
            generation = generations.get(str(projection.get("providerInstance")))
            merged.append(_merge_projection(projection, cached_record, generation))
        return merged

    async def _source_generations(self, journal: AsyncEngine) -> dict[str, int]:
        """Read the current peer generations after fetching the sidecar entries.

        Returns
        -------
        dict[str, int]
            For example, a reconnect updates every session of one peer at once.
        """
        table = source_generations.c
        async with journal.connect() as connection:
            rows = await connection.execute(
                sa.select(table.provider_instance, table.generation).where(
                    table.workspace_id == self.workspace_id
                )
            )
            return {row.provider_instance: row.generation for row in rows}

    async def _read_workspace_cache(
        self,
        session_ids: set[str],
    ) -> dict[str, tuple[int, str]]:
        """Read only requested cache keys in SQLite-safe parameter batches.

        Returns
        -------
        dict of str to tuple of int and str
            Cached base revision and runtime JSON, keyed by session ID.
        """
        records: dict[str, tuple[int, str]] = {}
        candidates = tuple(session_ids)
        async with self._engine.connect() as connection:
            for start in range(0, len(candidates), 500):
                batch = candidates[start : start + 500]
                result = await connection.execute(
                    sa.select(
                        _RUNTIME_CACHE.c.session_id,
                        _RUNTIME_CACHE.c.base_revision,
                        _RUNTIME_CACHE.c.runtime_json,
                    ).where(
                        _RUNTIME_CACHE.c.workspace_id == self.workspace_id,
                        _RUNTIME_CACHE.c.session_id.in_(batch),
                    )
                )
                records.update({
                    row.session_id: (row.base_revision, row.runtime_json)
                    for row in result
                })
        return records

    async def _prune_workspace(self, connection: AsyncConnection) -> None:
        """Delete rows beyond the workspace bound, keeping newest saves first."""
        excess_rows = (
            sa
            .select(_RUNTIME_CACHE.c.session_id)
            .where(_RUNTIME_CACHE.c.workspace_id == self.workspace_id)
            .order_by(
                _RUNTIME_CACHE.c.saved_at_ns.desc(),
                _RUNTIME_CACHE.c.session_id.asc(),
            )
            .offset(MAX_ROWS_PER_WORKSPACE)
        )
        await connection.execute(
            sa.delete(_RUNTIME_CACHE).where(
                _RUNTIME_CACHE.c.workspace_id == self.workspace_id,
                _RUNTIME_CACHE.c.session_id.in_(excess_rows),
            )
        )
