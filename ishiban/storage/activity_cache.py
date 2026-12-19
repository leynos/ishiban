"""Persist lazy session runtime in the activity sidecar outside the journal.

``ActivityCache`` extends ``SidecarDatabase`` from
``ishiban/storage/database.py``, which owns its sidecar engine setup,
initialization guard and bounded SQLite lock retries. For example, cached
runtime observations reload without replaying or mutating the journal.
"""

import time
import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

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

if typ.TYPE_CHECKING:
    from sqlalchemy.engine import URL
    from sqlalchemy.ext.asyncio import AsyncConnection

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


class ActivityCache(SidecarDatabase):
    """Store runtime observations in a bounded, workspace-scoped SQLite sidecar.

    For example, an unknown collector projection can recover a cached failed
    turn without changing its title or durable journal revision.
    """

    def __init__(
        self,
        journal_database_url: str | URL,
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

    async def remember(self, projection: dict[str, object]) -> None:
        """Upsert runtime evidence unless a newer durable revision is cached.

        For example, a delayed revision 7 observation cannot replace cached
        runtime for revision 8.

        Invalid identities, states and revisions fail before the SQL transaction.
        """
        self._require_initialized()
        session_id, base_revision, encoded_runtime = _cache_values(projection)
        saved_at_ns = time.time_ns()
        statement = sqlite_insert(_RUNTIME_CACHE).values(
            workspace_id=self.workspace_id,
            session_id=session_id,
            base_revision=base_revision,
            runtime_json=encoded_runtime,
            saved_at_ns=saved_at_ns,
        )
        excluded = statement.excluded
        upsert = statement.on_conflict_do_update(
            index_elements=[
                _RUNTIME_CACHE.c.workspace_id,
                _RUNTIME_CACHE.c.session_id,
            ],
            set_={
                "base_revision": excluded.base_revision,
                "runtime_json": excluded.runtime_json,
                "saved_at_ns": excluded.saved_at_ns,
            },
            where=_RUNTIME_CACHE.c.base_revision <= excluded.base_revision,
        )
        async with self._engine.begin() as connection:
            await connection.execute(upsert)
            await self._prune_workspace(connection)

    async def merge(
        self,
        projections: list[dict[str, object]],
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
        merged: list[dict[str, object]] = []
        for projection in projections:
            session_id = projection.get("sessionId")
            cached_record = (
                cached.get(session_id) if isinstance(session_id, str) else None
            )
            merged.append(_merge_projection(projection, cached_record))
        return merged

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
