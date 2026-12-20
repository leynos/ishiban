"""Guard the concurrency bound, store initialization guard and sweep counts."""

import asyncio
import contextlib
import logging
import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import (
    _SeededReconcilerSetup,
    assert_rejected_commit,
    blocking_reader_factory,
    idle_observation,
    idle_row,
    store_evidence,
    stub_reader_factory,
    targeted_envelope,
)
from storage_support import legacy_registry
from test_stale_active_reconciler import _seeded_reconciler

from ishiban.domain import ObservedSession
from ishiban.stale_active_read import ObservedRead
from ishiban.stale_active_reconciler import (
    STALE_ACTIVE_CONCURRENCY,
    StaleActiveOptions,
    StaleActiveReconciler,
)
from ishiban.storage.enrichment_writer import WatermarkObservation
from ishiban.storage.stale_reconciliation import Rejected
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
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


async def _sync_idle_observation(_session_id: str, _revision: int) -> ObservedSession:
    """Yield once and return one synced idle observation.

    Returns
    -------
    ObservedSession
        A persisted idle result ready to commit.
    """
    await asyncio.sleep(0)
    return idle_observation()


async def _assert_invalidation_refused(
    store: storage_support.Store,
    write: mock.AsyncMock,
    before: tuple[dict[str, object], list[dict[str, object]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Assert an invalidated read never wrote and left durable state intact."""
    assert write.await_count == 0, (
        "The refused commit must not call the guarded store write."
    )
    await assert_rejected_commit(store, before, caplog)


async def _commit_while_scope_held(
    reconciler: StaleActiveReconciler,
    generation: int,
    scope: _InstrumentedScope,
    *,
    while_held: cabc.Callable[[mock.AsyncMock], None],
) -> tuple[int, mock.AsyncMock]:
    """Run a commit while the publication lock is held, then release it.

    Returns
    -------
    tuple[int, AsyncMock]
        The reconcile count and the spy wrapping the guarded store write.

    Raises
    ------
    AssertionError
        If the commit completes before the held publication scope releases.
    """
    write = mock.AsyncMock(wraps=reconciler.store.reconcile_stale_observation)
    with mock.patch.object(reconciler.store, "reconcile_stale_observation", new=write):
        task: asyncio.Task[int] | None = None
        try:
            async with scope.lock:
                task = asyncio.create_task(reconciler.reconcile_once(generation))
                await asyncio.wait_for(scope.entering.wait(), 2)
                if task.done():
                    message = (
                        "The commit must wait while the publication scope is held."
                    )
                    raise AssertionError(message)
                while_held(write)
            result = await asyncio.wait_for(task, 2)
        finally:
            if task is not None:
                await cancel_and_reap((task,))
    return result, write


class _InstrumentedScope:
    """Signal a waiter just before it blocks on the held publication lock."""

    def __init__(self) -> None:
        """Create the lock and the acquisition-wait signal."""
        self.lock = asyncio.Lock()
        self.entering = asyncio.Event()

    @contextlib.asynccontextmanager
    async def __call__(self) -> cabc.AsyncIterator[None]:
        """Signal arrival, then wait until the test releases the lock."""
        self.entering.set()
        async with self.lock:
            yield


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
        registry=legacy_registry(),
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
    reconciler.note_catalogue([idle_row(sid) for sid in ids])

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
            WatermarkObservation(targeted_envelope(), 2, 0)
        )


@pytest.mark.asyncio
async def test_publication_scope_blocks_the_commit_until_released(
    tmp_path: pathlib.Path,
) -> None:
    """A finished read waits at the commit boundary while the scope is held."""
    scope = _InstrumentedScope()

    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(
            store,
            setup=_SeededReconcilerSetup(publication_scope=scope),
            reader_factory=stub_reader_factory(_sync_idle_observation),
        ) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):

        def assert_no_write_yet(write: mock.AsyncMock) -> None:
            """Assert the guarded store write has not started while held."""
            assert write.await_count == 0, (
                "The store write must not run while the scope is held."
            )

        result, write = await _commit_while_scope_held(
            reconciler,
            generation,
            scope,
            while_held=assert_no_write_yet,
        )
        assert write.await_count == 1, (
            "Releasing the scope must allow one guarded store write."
        )
    assert result == 1, "The commit must run once the scope is released."


@pytest.mark.asyncio
async def test_invalidation_inside_scope_refuses_the_waiting_commit(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The revision check runs after acquiring the scope, not before it."""
    scope = _InstrumentedScope()

    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(
            store,
            setup=_SeededReconcilerSetup(publication_scope=scope),
            reader_factory=stub_reader_factory(_sync_idle_observation),
        ) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        before = await store_evidence(store)
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            result, write = await _commit_while_scope_held(
                reconciler,
                generation,
                scope,
                while_held=lambda _write: reconciler.invalidate_catalogue(),
            )
        assert result == 0, (
            "Invalidation made while the scope was held must refuse the commit."
        )
        await _assert_invalidation_refused(store, write, before, caplog)


@pytest.mark.asyncio
async def test_direct_invalidation_during_an_in_flight_read_refuses_commit(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Directly invalidating the catalogue while a read runs blocks its commit."""
    read_started = asyncio.Event()
    release_read = asyncio.Event()
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(
            store,
            reader_factory=blocking_reader_factory(read_started, release_read),
        ) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        write = mock.AsyncMock(wraps=store.reconcile_stale_observation)
        before = await store_evidence(store)
        with (
            mock.patch.object(store, "reconcile_stale_observation", new=write),
            caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        ):
            task = asyncio.create_task(reconciler.reconcile_once(generation))
            try:
                await asyncio.wait_for(read_started.wait(), 2)
                reconciler.invalidate_catalogue()
                release_read.set()
                result = await asyncio.wait_for(task, 2)
            finally:
                release_read.set()
                await cancel_and_reap((task,))
        assert result == 0, "An in-flight read invalidated mid-read must not commit."
        await _assert_invalidation_refused(store, write, before, caplog)
