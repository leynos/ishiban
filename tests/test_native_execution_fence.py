"""Pause real native sweeps between result validation and guarded publication."""

import asyncio
import typing as typ
from unittest import mock

import msgspec
import pytest
from storage_support import EventOptions, envelope, observed_session, opened_store
from test_live_background_regressions import (
    _seed_collector,
    _sweep_confirmed_native_status,
)
from test_peer_native_status import _NATIVE, _PAGE, _collector, _publish, _sweep

from ishiban.domain import Turn
from ishiban.storage.projection_evidence import (
    projection_activity_watermark,
    projection_enrichment_fence,
)

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban import collector, native_sweep_batch, storage


async def _advance(store: storage.Store, change: str) -> None:
    """Commit intervening facts after a peer probe has already succeeded."""
    journal = store.journal("peer", upstream_workspace="remote")
    generation = await journal.current_generation()
    assert generation, "Require a registered source."
    if change == "generation":
        await journal.begin_generation()
        return
    if change == "metadata":
        await _publish(store, ["schedule"])
        return
    metadata = observed_session(source="metadata", state="unknown")
    changed = observed_session(state="unknown", latest_turn=Turn("new", "completed"))
    updates = {
        "turn": [EventOptions(event_type="turn.started", user_turn_id="new")],
        "private": [EventOptions(session=changed)],
        "private-aba": [
            EventOptions(session=changed),
            EventOptions(session=observed_session(state="unknown")),
        ],
        "removal-aba": [
            EventOptions(event_type="session.removed"),
            EventOptions(session=metadata),
        ],
    }
    for sequence, options in enumerate(updates[change], 1):
        event = envelope(sequence, options=options)
        await journal.ingest(
            msgspec.structs.replace(event, workspace_id="remote"), generation
        )


def _pause_publication(
    worker: collector.Collector, monkeypatch: pytest.MonkeyPatch
) -> asyncio.Event:
    """Signal that the real lookup has passed validation.

    Returns
    -------
    asyncio.Event
        A rendezvous before the publication lock admits the checked result.
    """
    ready = asyncio.Event()
    publish = worker.live_background.publish_native_status

    async def signal_publication(
        decision: native_sweep_batch.NativePublication,
        persist_entry: native_sweep_batch.NativePublisher,
    ) -> bool:
        """Resume through the real publication under the caller's lock.

        Returns
        -------
        bool
            Whether publication changed the durable projection.
        """
        ready.set()
        return await publish(decision, persist_entry)

    monkeypatch.setattr(
        worker.live_background, "publish_native_status", signal_publication
    )
    return ready


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize(
    "change",
    ["turn", "private", "private-aba", "removal-aba", "generation", "metadata"],
)
async def test_peer_native_result_waiting_for_publication(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    *,
    active: bool,
) -> None:
    """Only metadata can move between result validation and publication."""
    async with opened_store(tmp_path) as store:
        worker = await _collector(store, mock.AsyncMock(return_value=active))
        public = await _publish(store, [] if active else [_NATIVE])
        await worker.reconcile(_PAGE)
        before = await store.session_projection(public)
        assert before, "Capture the original public and private execution basis."
        ready = _pause_publication(worker, monkeypatch)
        async with worker.live_background.publication_scope():
            sweep = asyncio.create_task(_sweep(worker))
            await asyncio.wait_for(ready.wait(), 2)
            await _advance(store, change)
            intervening = await store.snapshot()
        changed = await sweep
        row = await store.session_projection(public)
        assert row, "Retain the peer."
        if change == "metadata":
            assert changed == 1, "Publish over unrelated metadata."
            expected = ["schedule", _NATIVE] if active else ["schedule"]
            assert row["backgroundTaskSources"] == expected, "Retain the schedule."
            return
        assert changed == 0, "Discard a result after execution or ownership changes."
        assert await store.snapshot() == intervening, "Append no stale event."
        assert (
            public in worker.background_tasks.native_background_sessions
        ) is not active, "Keep membership."
        if change in {"private", "private-aba", "removal-aba"}:
            assert projection_activity_watermark(row) == projection_activity_watermark(
                before
            ), "Preserve the public watermark."
            assert projection_enrichment_fence(row) > projection_enrichment_fence(
                before
            ), "Retain the private fence."


@pytest.mark.asyncio
async def test_primary_native_probe_cannot_overwrite_a_turn(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A primary CLI probe obeys the same post-validation execution guard."""
    async with opened_store(tmp_path) as store:
        worker = await _seed_collector(store, 2_000_000_000_000)
        ready = _pause_publication(worker, monkeypatch)
        async with worker.live_background.publication_scope():
            sweep = asyncio.create_task(_sweep_confirmed_native_status(worker))
            await asyncio.wait_for(ready.wait(), 2)
            options = EventOptions(event_type="turn.started", user_turn_id="new")
            await store.ingest(envelope(1, options=options), worker.generation)
            intervening = await store.snapshot()
        assert await sweep == 0, "A new turn supersedes the primary probe."
        assert await store.snapshot() == intervening, "Keep the accepted turn."
