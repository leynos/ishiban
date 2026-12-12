"""Guard stale-active reconciliation against unavailable and superseded reads."""

import asyncio
import typing as typ
from functools import partial
from unittest import mock

import pytest
import storage_support
from test_stale_active_reconciler import _seeded_reconciler

from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.lazy_activity import LazyActivity
from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.stale_active_reconciler import (
    MAX_STALE_ACTIVE_RECONCILES,
    StaleActiveReconciler,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.storage import Store


class _SequencedReader(LazyActivity):
    """Keep the real bounded cache while controlling targeted observations."""

    def __init__(
        self, observe: cabc.Callable[[str], cabc.Awaitable[ObservedSession]]
    ) -> None:
        """Bind one controlled observation source to the real lazy cache."""
        super().__init__("w1", "leynos")
        self._test_observe = observe

    async def _observe(self, session_id: str) -> ObservedSession:
        """Return the test observation through the inherited cache.

        Returns
        -------
        ObservedSession
            The controlled persisted result.
        """
        return await self._test_observe(session_id)


def _idle_observation(*, freshness: str = "synced") -> ObservedSession:
    """Build a persisted idle result for a targeted session read.

    Returns
    -------
    ObservedSession
        One idle observation with controlled freshness.
    """
    return ObservedSession(
        session_id="s1",
        machine_id="m1",
        title="Parallelize core distance",
        state="idle",
        source="persisted",
        freshness=freshness,
    )


def _catalogue_row(session_id: str, status: str = "idle") -> RawSession:
    """Build one Lody catalogue row with explicit persisted status.

    Returns
    -------
    RawSession
        Row naming the selected session and status.
    """
    return RawSession(
        id=session_id,
        status=RawSessionStatus(type=status),
        last_message_at=1_796_840_000_000,
    )


async def _read_after_release(
    _session_id: str,
    _revision: int,
    *,
    started: asyncio.Event,
    release: asyncio.Event,
) -> ObservedSession:
    """Return older persisted facts after the test publishes newer evidence.

    Returns
    -------
    ObservedSession
        The controlled stale targeted observation.
    """
    started.set()
    await release.wait()
    return _idle_observation()


def _start_blocked_reconcile(
    reconciler: StaleActiveReconciler,
    generation: int,
    started: asyncio.Event,
    release: asyncio.Event,
) -> asyncio.Task[int]:
    """Start one reconcile whose targeted read waits for a test barrier.

    Returns
    -------
    asyncio.Task[int]
        The owned reconcile task to await after releasing the barrier.
    """
    return asyncio.create_task(
        reconciler.reconcile_once(
            generation,
            read_session=partial(_read_after_release, started=started, release=release),
        )
    )


@pytest.mark.asyncio
async def test_unavailable_persisted_read_does_not_replace_active_evidence(
    tmp_path: pathlib.Path,
) -> None:
    """Persisted source with unavailable freshness cannot advance evidence."""
    async with storage_support.opened_store(tmp_path) as store:
        async with _seeded_reconciler(store) as (reconciler, generation, watermark):
            unavailable = mock.AsyncMock(
                return_value=_idle_observation(freshness="unavailable")
            )
            assert (
                await reconciler.reconcile_once(generation, read_session=unavailable)
                == 0
            ), "Unavailable freshness must not commit an idle outcome."
        current = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        assert current["state"] == "running", (
            "Unavailable result must leave the prior active state in place."
        )
        assert current["lastActivityEventId"] == watermark, (
            "Unavailable result must not advance execution evidence."
        )
        assert current["lastEvidenceGeneration"] == 1, (
            "Unavailable result must not claim current-generation evidence."
        )


@pytest.mark.asyncio
async def test_unavailable_front_page_rotates_to_later_stale_candidates(
    tmp_path: pathlib.Path,
) -> None:
    """Repeated bounded sweeps eventually probe a later eligible session."""
    count = MAX_STALE_ACTIVE_RECONCILES + 1
    async with storage_support.opened_store(tmp_path) as store:
        old_generation = await store.begin_generation()
        for index in range(count):
            session_id = f"s-{index:03d}"
            await store.ingest(
                Envelope(
                    1,
                    "stale-sessions",
                    index + 1,
                    1_796_839_000_000 + index,
                    store.workspace_id,
                    "session.changed",
                    session_id,
                    ObservedSession(
                        session_id=session_id,
                        machine_id="m1",
                        title=session_id,
                        state="running",
                        source="persisted",
                        freshness="synced",
                    ),
                ),
                old_generation,
            )
        generation = await store.begin_generation()
        reconciler = StaleActiveReconciler(store, "leynos")
        reconciler.note_catalogue([
            _catalogue_row(f"s-{index:03d}") for index in range(count)
        ])
        unavailable = mock.AsyncMock(return_value=None)
        try:
            assert (
                await reconciler.reconcile_once(generation, read_session=unavailable)
                == 0
            ), "Unavailable first-page reads must not commit evidence."
            first_ids = {call.args[0] for call in unavailable.await_args_list}
            assert len(first_ids) == MAX_STALE_ACTIVE_RECONCILES, (
                "One sweep must retain the per-sweep read bound."
            )
            unavailable.reset_mock()
            await reconciler.reconcile_once(generation, read_session=unavailable)
            second_ids = {call.args[0] for call in unavailable.await_args_list}
            assert len(second_ids) <= MAX_STALE_ACTIVE_RECONCILES, (
                "Rotation must retain the per-sweep read bound."
            )
            assert len(first_ids | second_ids) == count, (
                "The next sweep must reach a later session despite unavailable reads."
            )
        finally:
            await reconciler.reader.close()


async def _reconcile_after_intervening_change(
    store: Store, *, is_metadata_change: bool
) -> tuple[int, dict[str, object], int]:
    """Release an older targeted read after newer metadata or catalogue evidence.

    Returns
    -------
    tuple of int, dict, and int
        Reconcile count, final projection, and original activity watermark.
    """
    async with _seeded_reconciler(store) as (reconciler, generation, watermark):
        started = asyncio.Event()
        release = asyncio.Event()
        task = _start_blocked_reconcile(reconciler, generation, started, release)
        await asyncio.wait_for(started.wait(), 2)
        try:
            if is_metadata_change:
                await store.ingest(
                    Envelope(
                        1,
                        "newer-metadata",
                        1,
                        1_796_840_001_000,
                        store.workspace_id,
                        "snapshot",
                        "s1",
                        ObservedSession(
                            session_id="s1",
                            machine_id="m2",
                            title="Newer title",
                            archived=True,
                            state="unknown",
                            source="metadata",
                            freshness="synced",
                        ),
                    ),
                    generation,
                )
            else:
                reconciler.note_catalogue([_catalogue_row("s1", "running")])
        finally:
            release.set()
        count = await task
    current = typ.cast(
        "dict[str, object]",
        storage_support.as_snapshot(await store.snapshot())["sessions"][0],
    )
    return count, current, watermark


@pytest.mark.asyncio
async def test_metadata_only_observation_during_read_keeps_newer_metadata(
    tmp_path: pathlib.Path,
) -> None:
    """A targeted persisted result cannot restore older title or machine facts."""
    async with storage_support.opened_store(tmp_path) as store:
        _count, current, _watermark = await _reconcile_after_intervening_change(
            store, is_metadata_change=True
        )
    assert (current["title"], current["machineId"], current["archived"]) == (
        "Newer title",
        "m2",
        True,
    ), "A targeted read must not overwrite newer metadata-only evidence."


@pytest.mark.asyncio
async def test_catalogue_status_changed_during_read_prevents_reconciliation(
    tmp_path: pathlib.Path,
) -> None:
    """A new running catalogue row revokes earlier idle eligibility."""
    async with storage_support.opened_store(tmp_path) as store:
        count, current, watermark = await _reconcile_after_intervening_change(
            store, is_metadata_change=False
        )
    assert count == 0, "A latest running catalogue row must prevent the idle commit."
    assert current["lastActivityEventId"] == watermark, (
        "Revoked catalogue eligibility must keep the previous activity watermark."
    )


@pytest.mark.asyncio
async def test_rejected_read_is_not_reused_after_catalogue_revision(
    tmp_path: pathlib.Path,
) -> None:
    """A later eligible sweep observes again after rejecting an in-flight result."""
    started = asyncio.Event()
    release = asyncio.Event()
    reads = 0

    async def observe(_session_id: str) -> ObservedSession:
        """Return an older completed turn, then a newer failed outcome.

        Returns
        -------
        ObservedSession
            The persisted result for this real LazyActivity read.
        """
        nonlocal reads
        reads += 1
        if reads == 1:
            started.set()
            await release.wait()
        turn_state = "completed" if reads == 1 else "failed"
        return ObservedSession(
            session_id="s1",
            machine_id="m1",
            title="Parallelize core distance",
            state="idle",
            source="persisted",
            freshness="synced",
            latest_turn=Turn(f"turn-{reads}", turn_state),
        )

    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=lambda: _SequencedReader(observe)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        first = asyncio.create_task(reconciler.reconcile_once(generation))
        try:
            await asyncio.wait_for(started.wait(), 2)
            reconciler.note_catalogue([_catalogue_row("s1", "running")])
        finally:
            release.set()
        assert await first == 0, (
            "A catalogue change must reject the first in-flight result."
        )
        reconciler.note_catalogue([_catalogue_row("s1")])
        assert await reconciler.reconcile_once(generation) == 1, (
            "The newly eligible sweep must commit fresh persisted evidence."
        )
        current = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
    assert reads == 2, "A rejected cached result must not satisfy the later sweep."
    latest = current["latestTurn"]
    assert latest is not None, "A fresh read must retain the latest turn."
    assert latest["state"] == "failed", (
        "The current failed outcome must replace the older rejected turn."
    )
