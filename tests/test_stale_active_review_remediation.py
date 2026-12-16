"""Guard the concurrency bound, store initialisation guard and sweep counts."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import targeted_envelope

from ishiban.domain import ObservedSession
from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.stale_active_read import ObservedRead
from ishiban.stale_active_reconciler import (
    STALE_ACTIVE_CONCURRENCY,
    StaleActiveOptions,
    StaleActiveReconciler,
)
from ishiban.storage.stale_reconciliation import (
    Rejected,
    StaleReconciliationOperations,
    StaleReconciliationResources,
)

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
    """A store whose schema is not initialized raises before touching the journal."""
    async with storage_support.opened_store(tmp_path) as store:
        snapshot_before = storage_support.as_snapshot(await store.snapshot())
        events_before = storage_support.as_events(await store.events(after=0))
        resources = StaleReconciliationResources(
            workspace_id=store.workspace_id,
            engine=store._engine,
            write_lock=store._write_lock,
            journal_writer=store._writer,
            is_initialized=lambda: False,
        )
        operations = StaleReconciliationOperations(resources)
        with pytest.raises(RuntimeError):
            await operations.reconcile_stale_observation(
                targeted_envelope(),
                2,
                expected_activity_event_id=0,
            )
        assert storage_support.as_snapshot(await store.snapshot()) == snapshot_before, (
            "An uninitialized store must leave projections unchanged."
        )
        assert (
            storage_support.as_events(await store.events(after=0)) == events_before
        ), "An uninitialized store must not append a journal event."
