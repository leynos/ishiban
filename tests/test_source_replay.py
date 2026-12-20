"""Test independent source progress against one committed workspace cursor.

Exercise Store.journal and SourceJournal across interleaving, replay,
worker replacement, projection rollback and remote identity resolution.
Migration 0005 must retain both skipped receipts and published cursors.
"""

import contextlib
import sqlite3
import typing as typ

import msgspec
import pytest
import sqlalchemy as sa
import storage_support as support
from sqlalchemy.exc import IntegrityError

from ishiban import diagnostics
from ishiban.observation import CataloguePage, DiscoveredSession
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.source_policy import owns_collector
from ishiban.storage import Store, models
from ishiban.storage.source_fence import SourceRejection, SourceRejections

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.domain import Envelope


def _snapshot(sequence: int) -> Envelope:
    """Build a repeatable metadata snapshot to exercise skip receipts.

    Returns
    -------
    Envelope
        The same upstream session with a new position in the stream.
    """
    session = support.observed_session(state="unknown", source="metadata")
    return support.envelope(
        sequence, options=support.EventOptions(event_type="snapshot", session=session)
    )


async def _check_mixed_snapshot(store: Store, second: int, third: int) -> None:
    """Check projection ownership and sidecar isolation at the shared cursor."""
    snapshot = support.as_snapshot(await store.snapshot())
    assert snapshot["cursor"] == third, "The snapshot must include both commits."
    assert len(snapshot["sessions"]) == 2, "Both sessions must be visible."
    ref = ExternalSessionRef("local", "w1", "s1")
    public = await store.registry.bind(ref)
    projection = await store.session_projection(public.session_id)
    assert projection, "The local binding must locate the projection."
    assert projection["lastEventId"] == second, "Keep each session's own revision."
    restored = await store.remember_activity({**projection, "state": "idle"})
    assert restored, "Retain the sidecar result."
    assert await store.current_cursor() == third, "A lazy read is outside the journal."


@pytest.mark.asyncio
async def test_interleaved_sources_share_only_the_workspace_cursor(
    tmp_path: Path,
) -> None:
    """Equal raw identities and positions cannot cause cross-source deduplication."""
    async with support.opened_store(tmp_path) as store:
        legacy = store.journal(LEGACY_PROVIDER)
        local = store.journal("local")
        old = await legacy.begin_generation()
        generation = await local.begin_generation()
        first = await legacy.ingest(_snapshot(1), old)
        second = await local.ingest(_snapshot(1), generation)
        assert second > first, "Both sources must append."
        assert await local.ingest(_snapshot(2), generation) == second, (
            "The receipt must retain the local session cursor."
        )
        assert await legacy.checkpoint("stream-1") == 1, (
            "Local progress is independent."
        )
        event = support.envelope(
            2, options=support.EventOptions(session=support.observed_session())
        )
        third = await legacy.ingest(event, old)
        assert third > second, "The other source's skip cannot consume this identity."
        await _check_mixed_snapshot(store, second, third)

    async with support.opened_store(tmp_path) as reopened:
        replay = reopened.journal("local")
        assert await replay.checkpoint("stream-1") == 2, "Recover skipped progress."
        assert await replay.checkpoint("other") is None, "Do not invent a position."
        assert await replay.ingest(_snapshot(2), generation) == second, (
            "A replayed receipt must retain its original cursor."
        )
        assert await reopened.current_cursor() == third, "Replay must not append."


@pytest.mark.asyncio
async def test_source_generation_survives_restart_and_fences_only_one_worker(
    tmp_path: Path,
) -> None:
    """A restart supersedes one worker without invalidating its neighbour."""
    async with support.opened_store(tmp_path) as store:
        first = await store.journal("a").begin_generation()
        other = await store.journal("b").begin_generation()
    async with support.opened_store(tmp_path) as restarted:
        a = restarted.journal("a")
        current = await a.begin_generation()
        with support.rejected_source("stale_generation"):
            await a.ingest(_snapshot(1), first)
        assert await a.checkpoint("stream-1") is None, (
            "A stale write cannot checkpoint."
        )
        cursor = await restarted.journal("b").ingest(_snapshot(1), other)
        assert await a.ingest(_snapshot(1), current) > cursor, (
            "Both owners may progress."
        )
        with pytest.raises(RuntimeError, match="lose source replay ownership"):
            support.downgrade_database(
                tmp_path / "ishiban.sqlite3", "0003_skipped_stream_events"
            )


@pytest.mark.asyncio
async def test_interrupted_projection_rolls_back_source_progress(
    tmp_path: Path,
) -> None:
    """A failure after journal insertion must also undo ownership and checkpoint."""
    async with support.opened_store(tmp_path) as store:
        local = store.journal("local")
        generation = await local.begin_generation()
        baseline = await store.current_cursor()
        async with store._engine.begin() as connection:
            await connection.exec_driver_sql("""
                CREATE TRIGGER interrupt BEFORE INSERT ON sessions
                BEGIN SELECT RAISE(ABORT, 'interrupted'); END
            """)
        with pytest.raises(IntegrityError, match="interrupted"):
            await local.ingest(_snapshot(1), generation)
        assert await local.checkpoint("stream-1") is None, "Never skip a failed write."
        assert await store.current_cursor() == baseline, "No partial event may escape."
        async with store._engine.begin() as connection:
            count = await connection.scalar(
                sa.text("SELECT count(*) FROM session_bindings")
            )
            assert count == 0, "No owner may leak from an aborted write."
            await connection.exec_driver_sql("DROP TRIGGER interrupt")
        cursor = await local.ingest(_snapshot(1), generation)
        assert await local.ingest(_snapshot(1), generation) == cursor, "Retry once."
        with support.rejected_source("missing_identity"):
            await local.ingest(
                msgspec.structs.replace(_snapshot(2), stream_id=""), generation
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("table", [models.source_events, models.skipped_stream_events])
async def test_downgrade_rejects_isolated_replay_owner(
    tmp_path: Path, table: sa.Table
) -> None:
    """Either kind of receipt independently requires the provider-aware schema."""
    async with support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        cursor = await store.ingest(_snapshot(1), generation)
        assert await store.ingest(_snapshot(2), generation) == cursor, (
            "Seed one event and one skipped receipt."
        )
        # Simulate recovery with only one surviving ownership marker. Starting
        # a peer would let its generation or binding mask the guard under test.
        async with store._engine.begin() as connection:
            count = await connection.scalar(
                sa.select(sa.func.count()).select_from(models.source_generations)
            )
            assert count == 0, "A generation row would independently block downgrade."
            changed = await connection.execute(
                table
                .update()
                .where(table.c.stream_id == "stream-1")
                .values(provider_instance="local")
            )
            assert changed.rowcount == 1, "Change exactly one replay owner."
    with pytest.raises(RuntimeError, match="lose source replay ownership"):
        support.downgrade_database(
            tmp_path / "ishiban.sqlite3", "0003_skipped_stream_events"
        )


@pytest.mark.asyncio
async def test_migrate_positions_receipts_and_autoincrement(tmp_path: Path) -> None:
    """Preserve a high-water mark greater than the highest retained event ID."""
    async with support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        first = await store.ingest(_snapshot(1), generation)
        await store.ingest(_snapshot(2), generation)
        before = await store.events(0)
    database = tmp_path / "ishiban.sqlite3"
    support.downgrade_database(database, "0003_skipped_stream_events")
    with contextlib.closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "UPDATE sqlite_sequence SET seq = 100 WHERE name='source_events'"
        )
    async with support.opened_store(tmp_path) as upgraded:
        assert await upgraded.events(0) == before, "Do not rewrite existing SSE views."
        assert await upgraded.ingest(_snapshot(2), generation) == first, (
            "The old skip receipt must still deduplicate replay."
        )
        assert await upgraded.journal(LEGACY_PROVIDER).checkpoint("stream-1") == 2, (
            "Recover the old source position from its skip receipt."
        )
        assert await upgraded.ingest(_snapshot(1), generation) == first, (
            "Preserve the original committed identity."
        )
        await upgraded.begin_generation()
        assert await upgraded.current_cursor() == 101, "Never recycle a prior cursor."


@pytest.mark.asyncio
async def test_remote_discovery_and_stream_share_the_same_owner(tmp_path: Path) -> None:
    """A remote workspace resolves through discovery while local fences stay intact."""
    async with support.opened_store(tmp_path) as store:
        await store.begin_generation()
        expected = await store.begin_generation()
        ref = ExternalSessionRef("local", "remote", "s1")
        discovery = await store.registry.bind(ref)
        source = store.journal("local", upstream_workspace="remote")
        generation = await source.begin_generation()
        ready = msgspec.structs.replace(
            support.envelope(1, options=support.EventOptions(event_type="ready")),
            workspace_id="remote",
            session_id=None,
        )
        await source.ingest(ready, generation)
        remote = msgspec.structs.replace(_snapshot(2), workspace_id="remote")
        await source.ingest(remote, generation)
        view = support.as_snapshot(await store.snapshot())
        assert view["collector"]["generation"] == expected, "Keep the workspace fence."
        assert view["sessions"][0]["sessionId"] == discovery.session_id, (
            "A source event must reuse the public ID reserved by discovery."
        )
        with support.rejected_source("foreign_workspace"):
            await source.ingest(_snapshot(3), generation)
        with support.rejected_source("foreign_workspace"):
            await store.journal("local", upstream_workspace="other").begin_generation()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw", [b"\xff\x00", b"plain text", b'{"provenanceBase64":"/wA="}']
)
async def test_opaque_journal_provenance(tmp_path: Path, raw: bytes) -> None:
    """Preserve non-JSON source evidence across ingestion and duplicate replay."""
    async with support.opened_store(tmp_path) as store:
        journal = store.journal("local")
        generation = await journal.begin_generation()
        incoming = _snapshot(1)
        cursor = await journal.ingest(incoming, generation, raw=raw)
        replayed = await journal.ingest(incoming, generation, raw=raw)
        assert replayed == cursor, (
            "Repeated evidence must recover the original receipt."
        )
        async with store._engine.begin() as connection:
            payload = await connection.scalar(
                sa.text("SELECT payload_json FROM source_events WHERE id = :cursor"),
                {"cursor": cursor},
            )
        assert isinstance(payload, str), "The journal must contain a JSON receipt."
        assert msgspec.json.decode(payload, type=dict[str, bytes]) == {
            "provenanceBase64": raw
        }, "The source bytes must round-trip through the JSON journal."


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", [1, 2], ids=["committed", "skipped"])
async def test_superseded_legacy_worker_cannot_acknowledge_replay(
    tmp_path: Path, sequence: int
) -> None:
    """A stale worker cannot consume a duplicate as a successful hand-off."""
    async with support.opened_store(tmp_path) as store:
        journal = store.journal(LEGACY_PROVIDER)
        old = await journal.begin_generation()
        original = await journal.ingest(_snapshot(1), old)
        assert await journal.ingest(_snapshot(2), old) == original, (
            "Skip equal metadata."
        )
        current = await journal.begin_generation()
        before = await store.current_cursor()
        with support.rejected_source("stale_generation"):
            await journal.ingest(_snapshot(sequence), old)
        assert await journal.ingest(_snapshot(sequence), current) == original, (
            "The active worker can still acknowledge either receipt."
        )
        assert await store.current_cursor() == before, "No retry advances the journal."


@pytest.mark.asyncio
async def test_checkpoint_is_read_only_and_rejects_foreign_binding(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A checkpoint cannot change any journal row or expose another workspace."""
    reports: list[SourceRejection] = []
    rejections = SourceRejections(reports.append)
    async with support.opened_store(tmp_path) as store:
        source = store.journal("local")
        generation = await source.begin_generation()
        await source.ingest(_snapshot(1), generation)
        await source.ingest(_snapshot(2), generation)
        foreign = store.journal(
            "local", upstream_workspace="other", rejections=rejections
        )
        before = await store.snapshot()
        path = tmp_path / "ishiban.sqlite3"
        diagnostics.get_logger("root").flush_handlers()
        caplog.clear()
        with contextlib.closing(sqlite3.connect(path)) as database:
            rows = tuple(database.iterdump())
            assert await source.checkpoint("stream-1") == 2, "Include the receipt."
            assert await source.checkpoint("unseen") is None, "No invented progress."
            with support.rejected_source("foreign_workspace"):
                await foreign.checkpoint("stream-1")
            with support.rejected_source("foreign_workspace"):
                await foreign.current_generation()
            assert tuple(database.iterdump()) == rows, "Keep every table unchanged."
        assert await store.snapshot() == before, "Preserve the workspace view."
        diagnostics.get_logger("root").flush_handlers()
        assert not caplog.messages, "Checkpoint queries are silent."
        assert not reports, "No checkpoint failure reaches the command sink."
        with support.rejected_source("foreign_workspace"):
            await foreign.begin_generation()
        (failure,) = reports
        assert (failure.operation, failure.reason, failure.rejected) == (
            "begin_generation",
            "foreign_workspace",
            1,
        ), "Only the failed command may advance this bucket."


@pytest.mark.asyncio
async def test_observed_session_uses_store_id_factory(tmp_path: Path) -> None:
    """First contact through the stream must honour the same policy as discovery."""
    names = iter(("chosen-stream", "child", "parent"))
    store = Store(
        f"sqlite+aiosqlite:///{tmp_path / 'stream.sqlite3'}",
        "w1",
        new_session_id=names.__next__,
    )
    try:
        await store.initialize()
        source = store.journal("local")
        generation = await source.begin_generation()
        await source.ingest(_snapshot(1), generation)
        owner = await store.registry.owner("chosen-stream")
        assert owner == ExternalSessionRef("local", "w1", "s1"), (
            "Observation must reserve the injected public identity."
        )
        page = CataloguePage(
            workspace_id="w1",
            sessions=[DiscoveredSession(id="s2", parent_session_id="s3")],
        )
        child = (await source.reserve_catalogue_identities(page, generation)).sessions[
            0
        ]
        assert (child.id, child.parent_session_id) == ("child", "parent"), (
            "Catalogue discoveries must use the same factory."
        )
    finally:
        await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "label"),
    [(LEGACY_PROVIDER, "lody.observe"), ("local", "session.observe")],
)
@pytest.mark.parametrize("wire", [False, True])
async def test_source_policy_matches_journal_and_collector(
    tmp_path: Path, provider: str, label: str, *, wire: bool
) -> None:
    """Session labels and shared health must agree about the original source."""
    async with support.opened_store(tmp_path) as store:
        journal = store.journal(provider)
        generation = await journal.begin_generation()
        event = _snapshot(1)
        raw = b"  " + msgspec.json.encode(event) + b"\n" if wire else None
        await journal.ingest(event, generation, raw=raw)
        view = support.as_snapshot(await store.snapshot())
        assert (view["collector"].get("lastReceivedAt") is not None) == owns_collector(
            provider
        ), "Only the original observer updates collector receipt time."
        query = sa.text(
            "SELECT source, provider_instance, payload_json "
            "FROM source_events WHERE event_type='snapshot'"
        )
        async with store._engine.connect() as connection:
            row = (await connection.execute(query)).one()
        assert row.provider_instance == provider, "Preserve the exact source identity."
        if raw is not None:
            assert row.payload_json.encode() == raw, "Retain supplied wire bytes."
        assert row.source == label, "Use the source namespace."
        assert msgspec.json.decode(row.payload_json, type=type(event)) == event, (
            "The encoded fallback keeps upstream identities before translation."
        )
