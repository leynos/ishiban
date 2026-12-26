"""Guard stale-active reconciliation against unavailable and superseded reads."""

import asyncio
import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
import storage_support
from quiet_poll_support import reconcile_all
from stale_active_reader_support import (
    blocking_reader_factory,
    idle_observation,
    owned_blocked_reconcile,
    stub_reader_factory,
)
from test_stale_active_reconciler import _seeded_reconciler

from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.lazy_activity import LazyActivity
from ishiban.stale_active_read import ObservedRead

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.stale_active_reconciler import StaleActiveReconciler
    from ishiban.storage import Store


class _SequencedReader(LazyActivity):
    """Keep the real bounded cache while controlling targeted observations."""

    def __init__(
        self, observe: cabc.Callable[[str], cabc.Awaitable[ObservedSession]]
    ) -> None:
        """Bind one controlled observation source to the real lazy cache."""
        super().__init__("w1", "leynos")
        self._test_observe = observe

    async def _observe(self, session_id: str) -> ObservedRead:
        """Return the test observation through the inherited cache.

        Returns
        -------
        ObservedRead
            The controlled persisted result.
        """
        return ObservedRead(await self._test_observe(session_id))


@pytest.mark.asyncio
async def test_invalidated_catalogue_clears_membership_for_the_next_poll(
    tmp_path: pathlib.Path,
) -> None:
    """Invalidation must clear idle membership so a later poll reads nothing."""
    observations = mock.AsyncMock(return_value=idle_observation())
    async with storage_support.opened_store(tmp_path) as store:
        async with _seeded_reconciler(
            store, reader_factory=stub_reader_factory(observations)
        ) as (reconciler, generation, _watermark):
            reconciler.invalidate_catalogue()
            async with reconciler.owned_reader() as reader:
                has_committed = await reconciler.reconcile_session(
                    "s1", generation, reader=reader
                )
        assert not has_committed, "An invalidated catalogue must admit no session."
        assert observations.await_count == 0, (
            "A poll after invalidation must not start a targeted read."
        )
        current = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        assert current["state"] == "running", (
            "Invalidation without replacement rows must not commit idle evidence."
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [None, idle_observation(freshness="unavailable")],
    ids=["no-observation", "unavailable-freshness"],
)
async def test_unavailable_persisted_read_does_not_replace_active_evidence(
    tmp_path: pathlib.Path, result: ObservedSession | None
) -> None:
    """Neither a missing nor an unsynced observation can advance evidence."""
    unavailable = mock.AsyncMock(return_value=result)
    async with storage_support.opened_store(tmp_path) as store:
        async with _seeded_reconciler(
            store, reader_factory=stub_reader_factory(unavailable)
        ) as (reconciler, generation, watermark):
            assert await reconcile_all(reconciler, generation) == 0, (
                "Unavailable freshness must not commit an idle outcome."
            )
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


async def _reconcile_after_intervening_change(
    store: Store, *, is_metadata_change: bool
) -> tuple[int, dict[str, object], int]:
    """Release an older targeted read after newer metadata or catalogue evidence.

    Returns
    -------
    tuple of int, dict, and int
        Reconcile count, final projection, and original activity watermark.
    """
    started = asyncio.Event()
    release = asyncio.Event()
    async with _seeded_reconciler(
        store, reader_factory=blocking_reader_factory(started, release)
    ) as (reconciler, generation, watermark):
        task = asyncio.create_task(reconcile_all(reconciler, generation))
        async with owned_blocked_reconcile(task, release):
            await asyncio.wait_for(started.wait(), 2)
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
                reconciler.note_catalogue(frozenset())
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
        count, current, _watermark = await _reconcile_after_intervening_change(
            store, is_metadata_change=True
        )
    assert count == 1, "A metadata update must not block a valid idle reconcile."
    assert current["state"] == "idle", "The targeted idle result must commit."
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


@dc.dataclass(slots=True)
class _RevisionRace:
    """Keep the reader and catalogue transitions of one bounded race together."""

    reads: int = 0
    readers: list[_SequencedReader] = dc.field(default_factory=list)
    reconciler: StaleActiveReconciler | None = None

    async def observe(self, _session_id: str) -> ObservedSession:
        """Return an older completed turn, then a newer failed outcome.

        Returns
        -------
        ObservedSession
            The persisted result for this real LazyActivity read.
        """
        await asyncio.sleep(0)
        self.reads += 1
        assert self.reconciler is not None, "The race needs its owned reconciler."
        if self.reads == 1:
            self.reconciler.note_catalogue(frozenset())
        turn_state = "completed" if self.reads == 1 else "failed"
        return ObservedSession(
            session_id="s1",
            machine_id="m1",
            title="Parallelize core distance",
            state="idle",
            source="persisted",
            freshness="synced",
            latest_turn=Turn(f"turn-{self.reads}", turn_state),
        )

    def reader_factory(self) -> _SequencedReader:
        """Record each generation-owned reader for the lifetime assertion.

        Returns
        -------
        _SequencedReader
            The real bounded cache with controlled observation input.
        """
        reader = _SequencedReader(self.observe)
        self.readers.append(reader)
        return reader


@pytest.mark.asyncio
async def test_rejected_read_is_not_reused_after_catalogue_revision(
    tmp_path: pathlib.Path,
) -> None:
    """One generation reader must partition its real cache by catalogue revision."""
    race = _RevisionRace()
    async with storage_support.opened_store(tmp_path) as store:
        async with _seeded_reconciler(store, reader_factory=race.reader_factory) as (
            reconciler,
            generation,
            _watermark,
        ):
            race.reconciler = reconciler
            async with asyncio.timeout(2), reconciler.owned_reader() as reader:
                first = await reconciler.reconcile_session(
                    "s1", generation, reader=reader
                )
                reconciler.note_catalogue(frozenset({"s1"}))
                second = await reconciler.reconcile_session(
                    "s1", generation, reader=reader
                )
        current = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
    assert len(race.readers) == 1, "Both polls must share one generation-owned cache."
    assert (first, second) == (False, True), "Only the second poll may commit."
    assert race.reads == 2, "A rejected cached result must not satisfy the later poll."
    latest = current["latestTurn"]
    assert latest is not None, "A fresh read must retain the latest turn."
    assert latest["state"] == "failed", (
        "The current failed outcome must replace the older rejected turn."
    )
