"""Guard the concurrency bound, store initialization guard and sweep counts."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import stub_reader_factory, targeted_envelope
from test_stale_active_reconciler import _seeded_reconciler

from ishiban.domain import ObservedSession
from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.stale_active_read import ObservedRead
from ishiban.stale_active_reconciler import (
    STALE_ACTIVE_CONCURRENCY,
    StaleActiveOptions,
    StaleActiveReconciler,
)
from ishiban.storage.stale_reconciliation import Rejected

if typ.TYPE_CHECKING:
    import pathlib


def _stale_projection(session_id: str) -> dict[str, object]:
    """Build one earlier-generation active projection row.

    Returns
    -------
    dict[str, object]
        A running projection from generation 1 awaiting reconciliation.
    """
    return {
        "sessionId": session_id,
        "state": "running",
        "removed": False,
        "lastEvidenceGeneration": 1,
        "lastActivityEventId": 5,
    }


def _idle_row(session_id: str) -> RawSession:
    """Build one idle catalogue row matching a stale session.

    Returns
    -------
    RawSession
        Catalogue identity reporting an idle status.
    """
    return RawSession(
        id=session_id,
        last_message_at=1_796_840_000_000,
        status=RawSessionStatus(type="idle"),
    )


class _ConcurrencyProbe:
    """Record the peak number of overlapping targeted reads."""

    def __init__(self) -> None:
        """Start with no in-flight reads and a zero peak."""
        self.live = 0
        self.peak = 0
        self.entered = 0

    async def read(self, session_id: str, revision: int) -> ObservedSession:
        """Yield to the scheduler while counting overlapping read calls.

        Returns
        -------
        ObservedSession
            A synced idle observation for the probed session.
        """
        self.live += 1
        self.entered += 1
        self.peak = max(self.peak, self.live)
        try:
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        finally:
            self.live -= 1
        return ObservedSession(
            session_id=session_id,
            machine_id="m1",
            title="Title",
            state="idle",
            source="persisted",
            freshness="synced",
        )


class _ProbeReader:
    """Adapt the concurrency probe to the typed generation reader protocol."""

    def __init__(self, probe: _ConcurrencyProbe) -> None:
        """Bind the shared probe that records overlapping reads."""
        self._probe = probe

    async def read_outcome(
        self, session_id: str, revision: int, *, catalogue_revision: int | None = None
    ) -> ObservedRead:
        """Record one overlapping read and return a synced observation.

        Returns
        -------
        ObservedRead
            A synced idle observation from the probe.
        """
        del catalogue_revision
        return ObservedRead(await self._probe.read(session_id, revision))

    async def close(self) -> None:
        """Release the reader, which owns no subprocesses."""


@pytest.mark.asyncio
async def test_sweep_never_exceeds_the_stated_concurrency_bound() -> None:
    """More stale candidates than the bound must not overlap all their reads."""
    count = STALE_ACTIVE_CONCURRENCY * 2
    ids = [f"s{index}" for index in range(count)]
    probe = _ConcurrencyProbe()
    store = mock.Mock(
        workspace_id="w1",
        snapshot=mock.AsyncMock(
            return_value={"sessions": [_stale_projection(sid) for sid in ids]}
        ),
        reconcile_stale_observation=mock.AsyncMock(return_value=Rejected("not_stale")),
    )
    reconciler = StaleActiveReconciler(
        store,
        "leynos",
        StaleActiveOptions(reader_factory=lambda: _ProbeReader(probe)),
    )
    reconciler.note_catalogue([_idle_row(sid) for sid in ids])

    await reconciler.reconcile_once(2)

    assert probe.entered == count, "Every stale candidate must attempt one read."
    assert probe.peak <= STALE_ACTIVE_CONCURRENCY, (
        "The sweep must never exceed the stated concurrent-read bound."
    )
    assert probe.peak > 1, "Reads must still overlap up to the bound."


@pytest.mark.asyncio
async def test_uninitialized_store_refuses_before_any_write(
    tmp_path: pathlib.Path,
) -> None:
    """A store whose schema is not initialized refuses the guarded write.

    Building a ``Store`` without calling ``initialize`` exercises the guard
    through the public operation boundary, so no storage internals are read.
    """
    url = f"sqlite+aiosqlite:///{tmp_path / 'uninitialized.sqlite3'}"
    store = storage_support.Store(url, "w1")
    with pytest.raises(RuntimeError, match="not initialized"):
        await store.reconcile_stale_observation(
            targeted_envelope(), 2, expected_activity_event_id=0
        )


@pytest.mark.asyncio
async def test_publication_scope_blocks_the_commit_until_released(
    tmp_path: pathlib.Path,
) -> None:
    """A targeted result cannot commit while the publication scope is held."""
    release_scope = asyncio.Event()

    async def observed(_session_id: str, _revision: int) -> ObservedSession:
        """Return one synced idle observation immediately.

        Returns
        -------
        ObservedSession
            A persisted idle result ready to commit.
        """
        await asyncio.sleep(0)
        return ObservedSession(
            session_id="s1",
            machine_id="m1",
            title="Parallelize core distance",
            state="idle",
            source="persisted",
            freshness="synced",
        )

    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(observed)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        async with reconciler.publication_scope():
            task = asyncio.create_task(reconciler.reconcile_once(generation))
            await asyncio.sleep(0.05)
            assert not task.done(), (
                "The commit must wait while the publication scope is held."
            )
            release_scope.set()
        result = await asyncio.wait_for(task, 2)
    assert result == 1, "The commit must run once the scope is released."
