"""Exercise catalogue adapter failures and the two partial sweep policies."""

import typing as typ
from unittest import mock

import msgspec
import pytest
from stale_active_reader_support import idle_observation, stub_reader_factory
from storage_support import as_snapshot, observed_session, opened_store
from test_collector_enrichment import _catalogue_entry, _metadata_envelope

from ishiban import lody_source
from ishiban.background_tasks import BackgroundTaskTracker
from ishiban.live_background_probe import LiveBackgroundSweeper
from ishiban.observation import ProtocolError
from ishiban.stale_active_reconciler import StaleActiveOptions, StaleActiveReconciler

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_partial_native_sweep_retains_untouched_candidate_and_entry() -> None:
    """A partial page removes only its own rows and fences earlier decisions."""
    sweeper = LiveBackgroundSweeper("leynos", "lody", BackgroundTaskTracker())
    entries = {key: _catalogue_entry(key) for key in ("a", "b")}
    sweeper.note_catalogue(entries)
    revision = sweeper.catalogue_revision
    sweeper.exclude_partial(frozenset({"a"}))
    assert sweeper.published_ids == {"b"}, "Probe only the untouched candidate."
    assert not sweeper.is_current_metadata(entries["a"]), "Drop the touched entry."
    assert sweeper.is_current_metadata(entries["b"]), "Keep the untouched entry."
    assert sweeper.catalogue_revision > revision, "Fence in-flight probes."


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [True, False])
async def test_stale_repair_after_catalogue_invalidation(
    tmp_path: Path, *, partial: bool
) -> None:
    """Only untouched rows may be read and repaired after partial publication."""
    async with opened_store(tmp_path) as store:
        previous = await store.begin_generation()
        for seq, key in enumerate(("a", "b"), 1):
            running = msgspec.structs.replace(observed_session(), session_id=key)
            event = msgspec.structs.replace(
                _metadata_envelope(key, seq), session=running
            )
            await store.ingest(event, previous)
        generation = await store.begin_generation()
        read = mock.AsyncMock(
            return_value=msgspec.structs.replace(idle_observation(), session_id="b")
        )
        worker = StaleActiveReconciler(
            store,
            "leynos",
            StaleActiveOptions(reader_factory=stub_reader_factory(read)),
        )
        worker.note_catalogue(frozenset({"a", "b"}))
        if partial:
            worker.invalidate_sessions(frozenset({"a"}))
        else:
            worker.invalidate_catalogue()
        # Ask about both rows so that the service itself must refuse a fenced one.
        async with worker.owned_reader() as reader:
            outcomes = [
                await worker.reconcile_session(key, generation, reader=reader)
                for key in ("a", "b")
            ]
        committed = sum(outcomes)
        sessions = as_snapshot(await store.snapshot())["sessions"]
        states = {row["sessionId"]: row["state"] for row in sessions}
        if partial:
            read.assert_awaited_once_with("b", mock.ANY)
            assert committed == 1, "Repair the remaining stale row."
            assert states == {"a": "running", "b": "idle"}, "Keep A untouched."
        else:
            read.assert_not_awaited()
            assert committed == 0, "Full invalidation leaves nothing to repair."
            assert states == {"a": "running", "b": "running"}, "Retain both rows."


@pytest.mark.asyncio
async def test_discovery_translates_malformed_catalogue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expose the stable port failure without quoting the decoder's input."""
    read = mock.AsyncMock(side_effect=msgspec.DecodeError("private payload"))
    monkeypatch.setattr(lody_source, "read_catalogue", read)
    with pytest.raises(ProtocolError, match=r"^Catalogue response is malformed\.$"):
        await lody_source.LodySource("leynos").discover()
