"""Keep provider replay, collector health and auxiliary reads independent.

Exercise SourceJournal through Store and the API to check owner isolation
in enrichment, snapshots and event streams. Generated sequences verify
replay and worker replacement across independent provider histories.
"""

import contextlib
import copy
import pathlib
import tempfile
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support as support
from board_replay_support import replay_events
from falcon import testing
from hypothesis import example, given, settings
from hypothesis import strategies as st
from quiet_poll_support import enrich_unknown
from sqlalchemy.exc import IntegrityError
from test_collector_enrichment import _fake_readers
from test_live_background_regressions import _recent_session
from test_source_replay import _snapshot

from ishiban import diagnostics
from ishiban.activity_enrichment import CollectorEnricher
from ishiban.api import create_app
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.health_projection import board_health
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.session_show import SessionShowMetadata

if typ.TYPE_CHECKING:
    from ishiban.storage import Store


async def _secondary(store: Store) -> str:
    """Publish one unknown session with the same raw identity as the default.

    Returns
    -------
    str
        A public ID a legacy reader could also recognize.
    """
    journal = store.journal("local")
    await journal.ingest(_snapshot(1), await journal.begin_generation())
    binding = await store.registry.bind(ExternalSessionRef("local", "w1", "s1"))
    return binding.session_id


@pytest.mark.asyncio
async def test_legacy_sweep_cannot_enrich_a_matching_secondary_id(
    tmp_path: pathlib.Path,
) -> None:
    """An exact identity match in the wrong provider is still foreign evidence."""
    async with support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        public = await _secondary(store)
        before = await store.snapshot()
        enricher = CollectorEnricher(store, "workspace")
        enricher.replace_catalogue([
            _recent_session("parent", 10_000),
            copy.replace(_recent_session(public, 10_000), parent_session_id="parent"),
        ])
        observed = msgspec.structs.replace(
            support.observed_session(), session_id=public
        )
        activity = mock.AsyncMock(return_value=observed)
        show = mock.AsyncMock(
            return_value=SessionShowMetadata(public, None, None, None)
        )
        readers = InjectedReaderPorts(activity, show)
        await enrich_unknown(enricher, generation, readers=readers)
        await enricher.enrich_once(generation, readers=readers)
        activity.assert_not_awaited()
        show.assert_not_awaited()
        assert await store.snapshot() == before, (
            "Keep the foreign projection untouched."
        )


def _check_health(actual: object, baseline: object) -> None:
    """Require fresh secondary receipts and an unchanged primary projection."""
    health = msgspec.convert(actual, type=dict[str, object])
    sources = msgspec.convert(health.pop("sources"), type=list[dict[str, object]])
    assert health == baseline, "The primary receipt must remain unchanged."
    assert len(sources) == 1, "Only one peer is configured."
    assert sources[0]["providerInstance"] == "local", "Identify the receiving peer."
    assert sources[0]["lastReceivedAt"], "The peer must record its receipt."


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["snapshot", "ready", "error"])
async def test_secondary_progress_preserves_legacy_health(
    tmp_path: pathlib.Path,
    kind: str,
) -> None:
    """Secondary replay must advance the cursor without refreshing legacy health."""
    async with support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.health("disconnected", generation, "lost primary")
        baseline = support.as_snapshot(await store.snapshot())
        journal = store.journal("local")
        event = (
            _snapshot(1)
            if kind == "snapshot"
            else support.envelope(1, options=support.EventOptions(event_type=kind))
        )
        peer_generation = await journal.begin_generation()
        baseline_cursor = await store.current_cursor()
        cursor = await journal.ingest(event, peer_generation)
        current = support.as_snapshot(await store.snapshot())
        stream = replay_events(store).tail(baseline_cursor)
        try:
            frame = await anext(stream)
            assert frame.event_id == str(cursor), "Expose the secondary commit."
            if kind != "snapshot":
                assert msgspec.convert(frame.json, type=dict[str, object])[
                    "projection"
                ] == board_health(
                    msgspec.convert(current["collector"], type=dict[str, object])
                ), "Stream public health at the same revision."
        finally:
            await stream.aclose()
        _check_health(current["collector"], baseline["collector"])
        assert current["cursor"] == cursor, "Advance the shared journal."


@pytest.mark.asyncio
async def test_same_raw_identity_has_independent_activity_sidecars(
    tmp_path: pathlib.Path,
) -> None:
    """Saving either owner's activity cannot overwrite the other owner's result."""
    async with support.opened_store(tmp_path) as store:
        await store.ingest(_snapshot(1), await store.begin_generation())
        public = await _secondary(store)
        before = await store.snapshot()
        rows = []
        for session_id, state in (("s1", "running"), (public, "idle")):
            row = await store.session_projection(session_id)
            assert row, "Each owner must have an unknown projection."
            rows.append(row)
            await store.remember_activity({**row, "state": state})
        restored = await store.restore_activity(rows)
        assert [item["state"] for item in restored] == ["running", "idle"], (
            "Isolate overlays."
        )
        assert await store.snapshot() == before, "Sidecars cannot change the journal."


_IDENTIFIER = st.from_regex(r"[a-z][a-z0-9-]{0,15}", fullmatch=True)


@given(
    providers=st.lists(_IDENTIFIER, min_size=2, max_size=2, unique=True),
    stream=_IDENTIFIER,
    first=st.integers(min_value=1, max_value=2**31),
    order=st.lists(st.integers(min_value=0, max_value=1), max_size=6),
)
@example(providers=[LEGACY_PROVIDER, "local"], stream="stream-1", first=1, order=[1, 0])
@settings(max_examples=12, deadline=None)
@pytest.mark.asyncio
async def test_source_interleaving_keeps_distinct_replay_positions(
    providers: list[str], stream: str, first: int, order: list[int]
) -> None:
    """Every fresh position advances once and every retry retains its own cursor."""
    with tempfile.TemporaryDirectory(prefix="source-order-") as directory:
        async with support.opened_store(pathlib.Path(directory)) as store:
            generations = {
                key: await store.journal(key).begin_generation() for key in providers
            }
            positions: dict[str, int] = {}
            cursor = await store.current_cursor()
            options = support.EventOptions(event_type="ready", stream_id=stream)
            # Force a collision on the first position even for a one-sided suffix.
            for index in (0, 1, *order):
                owner = providers[index]
                journal = store.journal(owner)
                positions[owner] = positions.get(owner, first - 1) + 1
                event = support.envelope(positions[owner], options=options)
                committed = await journal.ingest(event, generations[owner])
                assert committed > cursor, "Append once to the workspace order."
                assert await journal.ingest(event, generations[owner]) == committed, (
                    "Replay once."
                )
                cursor = committed
                for key in providers:
                    assert await store.journal(key).checkpoint(stream) == positions.get(
                        key
                    ), "Keep checkpoints independent."
            assert await store.current_cursor() == cursor, "Never append a replay."


@pytest.mark.asyncio
@pytest.mark.parametrize("primary_generation", [1, 2])
async def test_secondary_evidence_identifies_its_own_generation(
    tmp_path: pathlib.Path, primary_generation: int
) -> None:
    """Snapshot and replay retain peer ownership despite overlapping generations."""
    async with support.opened_store(tmp_path) as store:
        for _ in range(primary_generation):
            await store.begin_generation()
        journal = store.journal("private-host")
        generation = await journal.begin_generation()
        event = support.envelope(
            1, options=support.EventOptions(session=support.observed_session())
        )
        cursor = await journal.ingest(event, generation)
        async with testing.ASGIConductor(create_app(store)) as api:
            snapshot = (await api.simulate_get("/api/v1/snapshot")).json
            dump = (await api.simulate_get("/.json")).json
            assert dump["collector"] == snapshot["collector"], (
                "Export the same aliases."
            )
            async with contextlib.aclosing(
                replay_events(store).tail(cursor - 1)
            ) as stream:
                frame = await anext(stream)
        session = snapshot["sessions"][0]
        assert snapshot["collector"]["generation"] == primary_generation, (
            "Keep primary progress."
        )
        assert session["lastEvidenceGeneration"] == generation == 1, (
            "Keep the peer generation."
        )
        assert (
            snapshot["collector"]["sources"][0]["providerInstance"]
            == session["providerInstance"]
        ), "Match session and source aliases."
        assert session["providerInstance"].startswith("source:"), (
            "Hide the private source name."
        )
        assert (
            msgspec.convert(frame.json, type=dict[str, object])["projection"] == session
        ), "Replay the same owner."


@pytest.mark.asyncio
async def test_quiet_primary_enrichment_keeps_peer_and_shared_cursor(
    tmp_path: pathlib.Path,
) -> None:
    """SSE and the snapshot agree after quiet activity with colliding raw IDs."""
    async with support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(_snapshot(1), generation)
        peer = await _secondary(store)
        previous = await store.session_projection(peer)
        cursor = await store.current_cursor()
        worker = CollectorEnricher(store, "workspace")
        worker.replace_catalogue([_recent_session("s1", 10_000)])
        committed = await enrich_unknown(
            worker, generation, readers=InjectedReaderPorts(*_fake_readers([]))
        )
        assert committed == 1, "Backfill only the hosted session."
        assert await store.session_projection(peer) == previous, "Retain peer evidence."
        async with testing.ASGIConductor(create_app(store)) as api:
            snapshot = (await api.simulate_get("/api/v1/snapshot")).json
            async with contextlib.aclosing(replay_events(store).tail(cursor)) as stream:
                frame = await anext(stream)
        event = msgspec.convert(frame.json, type=dict[str, object])
        assert event["projection"] == next(
            row for row in snapshot["sessions"] if row["sessionId"] == "s1"
        ), "Replay the same hosted projection."
        assert snapshot["cursor"] == cursor + 1, "Advance the shared snapshot."
        assert frame.event_id == str(cursor + 1), (
            "A single quiet write advances the shared feed exactly once."
        )
        assert event["eventType"] == "activity.enriched", "Retain quiet semantics."


async def _interrupt_after_append(store: Store, sequence: int, generation: int) -> None:
    """Abort a projection after its event row has been inserted in this transaction."""
    source = store.journal("local")
    before = await store.snapshot()
    event = support.envelope(
        sequence, options=support.EventOptions(session=support.observed_session())
    )
    async with store._engine.begin() as connection:
        await connection.exec_driver_sql("""
            CREATE TRIGGER stop_projection BEFORE INSERT ON sessions
            WHEN EXISTS (SELECT 1 FROM source_events WHERE event_type='session.changed')
            BEGIN SELECT RAISE(ABORT, 'projection interrupted'); END
        """)
    try:
        with pytest.raises(IntegrityError, match="projection interrupted"):
            await source.ingest(event, generation)
    finally:
        async with store._engine.begin() as connection:
            await connection.exec_driver_sql("DROP TRIGGER stop_projection")
    assert await store.snapshot() == before, "Roll back the event and its projection."


@given(
    actions=st.lists(
        st.sampled_from(("skip", "fail", "reconnect", "restart", "interrupt")),
        min_size=1,
        max_size=6,
    )
)
@example(actions=["interrupt", "skip", "reconnect", "restart", "interrupt", "skip"])
@settings(max_examples=12, deadline=None)
@pytest.mark.asyncio
async def test_receipt_progress_survives_worker_changes(actions: list[str]) -> None:
    """An interrupted or superseded writer cannot move any durable position."""
    with tempfile.TemporaryDirectory(prefix="source-receipts-") as directory:
        path = pathlib.Path(directory)
        async with support.opened_store(path) as store:
            journal = store.journal("local")
            generation = await journal.begin_generation()
            cursor = await journal.ingest(_snapshot(1), generation)
        position = 1
        workspace_cursor = cursor
        for action in actions:
            async with support.opened_store(path) as reopened:
                source = reopened.journal("local")
                match action:
                    case "reconnect":
                        generation = await source.begin_generation()
                        latest = await reopened.current_cursor()
                        assert latest >= workspace_cursor, "Never recycle a cursor."
                        workspace_cursor = latest
                    case "interrupt":
                        await _interrupt_after_append(
                            reopened, position + 1, generation
                        )
                    case "fail":
                        invalid = msgspec.structs.replace(
                            _snapshot(position + 1), version=2
                        )
                        with pytest.raises(ValueError, match=r"^$"):
                            await source.ingest(invalid, generation)
                    case "skip":
                        position += 1
                if generation > 1:
                    with support.rejected_source("stale_generation"):
                        await source.ingest(_snapshot(position), generation - 1)
                assert await source.ingest(_snapshot(position), generation) == cursor, (
                    "Skip and replay both retain the original session revision."
                )
                assert await source.checkpoint("stream-1") == position, (
                    "Only accepted snapshots advance progress."
                )
                assert await reopened.current_cursor() == workspace_cursor, (
                    "No new projection."
                )


@pytest.mark.asyncio
async def test_invalid_handle_is_silent(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Binding validation reports a typed failure without recording a command."""
    async with support.opened_store(tmp_path) as store:
        with support.rejected_source("missing_identity"):
            store.journal("")
        with support.rejected_source("foreign_workspace"):
            store.journal(LEGACY_PROVIDER, upstream_workspace="other")
        diagnostics.get_logger("root").flush_handlers()
        assert not caplog.messages, "Construction cannot emit diagnostics."
        journal = store.journal(LEGACY_PROVIDER)
        with support.rejected_source("foreign_workspace"):
            await journal.ingest(
                msgspec.structs.replace(_snapshot(1), workspace_id="other"), 1
            )
        diagnostics.get_logger("root").flush_handlers()
        (warning,) = caplog.messages
        assert warning.endswith(" rejected=1"), "Only the command should count."


@pytest.mark.asyncio
async def test_checkpoint_does_not_register_a_source(tmp_path: pathlib.Path) -> None:
    """A reader may check for resume data before starting a first generation."""
    async with support.opened_store(tmp_path) as store:
        source = store.journal("local", upstream_workspace="first")
        assert await source.checkpoint("stream-1") is None, "No accepted position yet."
        attached = store.journal("local", upstream_workspace="actual")
        with support.rejected_source("unregistered_source"):
            await attached.ingest(
                msgspec.structs.replace(_snapshot(1), workspace_id="actual"), 1
            )
        assert await store.current_cursor() == 0, "No event before registration."
        assert await attached.begin_generation() == 1, "No read may pin the workspace."
        cursor = await store.current_cursor()
        assert await attached.checkpoint("stream-1") is None, "Still no position."
        with support.rejected_source("foreign_workspace"):
            await source.checkpoint("stream-1")
        assert await store.current_cursor() == cursor, "No read may append."
