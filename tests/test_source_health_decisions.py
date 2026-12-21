"""Verify that only accepted peer decisions expose fixed health categories."""

import functools
import typing as typ
from unittest import mock

import msgspec
import pytest
import sqlalchemy as sa
from sqlalchemy import event as sql_event
from storage_support import envelope, opened_store

from ishiban import diagnostics
from ishiban.observation_journal import SourceIdentityError
from ishiban.source_health import HealthReport, HealthState, conflict_report
from ishiban.source_policy import receipt_target
from ishiban.storage.health_queries import (
    Attachment,
    MissingHealthError,
    read_attachment,
    read_collector_row,
    require_attachment,
    require_collector,
    with_sources,
)
from ishiban.storage.journal_writer import finish_event
from ishiban.storage.models import collector_state, source_events, source_generations
from ishiban.storage.reader import read_snapshot
from ishiban.storage.source_health import disable_conflict, update_source

if typ.TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncConnection


@pytest.mark.asyncio
async def test_peer_reports_only_committed_transitions(
    tmp_path: Path,
) -> None:
    """A replay, repeated phase and stale report cannot announce a transition."""
    provider = "private-provider"
    reporter = mock.Mock()
    async with opened_store(tmp_path) as store:
        peer = store.journal(provider, report_transition=reporter)
        conflict = store.journal(
            provider,
            upstream_workspace="private-workspace",
            report_transition=reporter,
        )
        error = msgspec.structs.replace(
            envelope(1), type="error", session_id=None, error="private failure"
        )
        generation = await peer.begin_generation()
        await peer.health("following", generation)
        await peer.health("following", generation, "private diagnosis")
        await peer.health("connecting", generation)
        await peer.ingest(error, generation)
        await peer.ingest(error, generation)
        await peer.ingest(
            msgspec.structs.replace(error, type="ready", sequence=2, error=None),
            generation,
        )
        for _ in range(2):
            with pytest.raises(SourceIdentityError):
                await conflict.begin_generation()
    assert reporter.call_args_list == [
        mock.call(provider, state)
        for state in ("connecting", "following", "error", "catalogue_ready", "disabled")
    ], "Only a committed change can reach the reporter."


@pytest.mark.asyncio
async def test_injected_reporter_redacts_provider_and_diagnostic(
    tmp_path: Path,
) -> None:
    """Check the collector INFO record without replacing global loggers."""
    logger = mock.Mock(spec=diagnostics.LoggerSink)
    provider = "private-provider"
    async with opened_store(tmp_path) as store:
        peer = store.journal(
            provider,
            report_transition=functools.partial(
                diagnostics.report_source_transition, logger=logger
            ),
        )
        generation = await peer.begin_generation()
        await peer.health("following", generation, "private diagnosis")
    tag = diagnostics.identity_tag(provider)
    assert logger.info.call_args_list == [
        mock.call(
            "operation=source.health decision=independent "
            f"provider_tag={tag} state={state}"
        )
        for state in ("connecting", "following")
    ], "Expose only accepted phase decisions and the pseudonymous source."


@pytest.mark.asyncio
async def test_ready_after_following_records_only_the_receipt(tmp_path: Path) -> None:
    """A new heartbeat can arrive with a phase that the collector already passed."""
    async with opened_store(tmp_path) as store:
        peer = store.journal("peer")
        generation = await peer.begin_generation()
        await peer.health("following", generation, "keep this warning")
        ready = msgspec.structs.replace(envelope(1), type="ready", session_id=None)
        cursor = await peer.ingest(ready, generation)
        async with peer.engine.connect() as connection:
            event = (
                (
                    await connection.execute(
                        sa.select(source_events).filter_by(id=cursor)
                    )
                )
                .mappings()
                .one()
            )
            row = (
                (await connection.execute(sa.select(source_generations)))
                .mappings()
                .one()
            )
        assert row["last_event_id"] == cursor, "Receipt advances despite a stale phase."
        assert row["last_received_at"] == event["received_at"], (
            "Use the event timestamp."
        )
        assert row["state"] == "following", "Do not demote the peer."
        assert row["last_error"] == "keep this warning", "Preserve the diagnostic."
        before = await store.snapshot()
        assert await peer.ingest(ready, generation) == cursor, (
            "Recognize duplicate replay."
        )
        assert await store.snapshot() == before, "The duplicate is not a heartbeat."


async def _rows(connection: AsyncConnection) -> list[object]:
    """Snapshot the raw rows on the query connection.

    Returns
    -------
    list of object
        Every generation, collector and journal row, including receipts.
    """
    return [
        (await connection.execute(sa.select(table))).all()
        for table in (source_generations, collector_state, source_events)
    ]


@pytest.mark.asyncio
async def test_health_queries_never_modify_generation_projection_or_journal(
    tmp_path: Path,
) -> None:
    """Check each read independently with populated primary and peer health."""
    async with opened_store(tmp_path) as store:
        await store.begin_generation()
        peer = store.journal("peer")
        generation = await peer.begin_generation()
        await peer.health("following", generation)
        async with peer.engine.begin() as connection:
            before = await _rows(connection)
            attachment = await read_attachment(connection, ("w1", "peer"))
            assert attachment == Attachment("w1", "following"), "Read the bound phase."
            assert await _rows(connection) == before, "An attachment read cannot write."
            collector = await read_collector_row(connection, "w1")
            assert collector is not None, "Initialization supplies the shared row."
            assert collector["generation"] == 1, "Read the active generation."
            assert await _rows(connection) == before, (
                "The collector query cannot write."
            )
            snapshot = await read_snapshot(connection, "w1")
            assert await _rows(connection) == before, (
                "Snapshot reads cannot mutate health."
            )
            health = await with_sources(connection, "w1", {})
            assert await _rows(connection) == before, (
                "Attaching sources cannot change them."
            )
            assert (
                health["sources"]
                == typ.cast("dict[str, object]", snapshot["collector"])["sources"]
            ), "Both views include peer health."
        assert await peer.current_generation() == generation, "Read the live peer."
        async with peer.engine.connect() as connection:
            assert await _rows(connection) == before, (
                "A generation query cannot modify any row."
            )


def test_unknown_health_states_are_rejected_before_logging() -> None:
    """An untyped caller cannot smuggle provider details into a state label."""
    with pytest.raises(ValueError, match=r"^Invalid source health state[.]$"):
        HealthReport(typ.cast("HealthState", "private failure"))


@pytest.mark.asyncio
async def test_rolled_back_phase_is_never_announced(tmp_path: Path) -> None:
    """A failed projection must leave both the journal and the operator log quiet."""
    async with opened_store(tmp_path) as store:
        reporter = mock.Mock()
        peer = store.journal("peer", report_transition=reporter)
        generation = await peer.begin_generation()
        ready = msgspec.structs.replace(envelope(1), type="ready", session_id=None)
        before = await store.snapshot()
        with (
            mock.patch(
                "ishiban.storage.writer.finish_event", side_effect=OSError("rollback")
            ),
            pytest.raises(OSError, match="rollback"),
        ):
            await peer.ingest(ready, generation)
        reporter.assert_called_once_with("peer", "connecting")
        assert await store.snapshot() == before, "Discard the uncommitted phase."


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["begin_generation", "health", "ingest"])
async def test_transition_waits_for_commit(tmp_path: Path, command: str) -> None:
    """A failed commit after all projection writes emits no transition."""
    reporter = mock.Mock()
    async with opened_store(tmp_path) as store:
        peer = store.journal("peer", report_transition=reporter)
        generation = await peer.begin_generation()
        reporter.reset_mock()
        before = await store.snapshot()
        ready = msgspec.structs.replace(envelope(1), type="ready", session_id=None)
        perform = {
            "begin_generation": peer.begin_generation,
            "health": functools.partial(peer.health, "following", generation),
            "ingest": functools.partial(peer.ingest, ready, generation),
        }
        failure = mock.Mock(side_effect=OSError("commit failed"))
        engine = peer.engine.sync_engine
        sql_event.listen(engine, "commit", failure)
        try:
            with pytest.raises(OSError, match="commit failed"):
                await perform[command]()
        finally:
            sql_event.remove(engine, "commit", failure)
        failure.assert_called_once()
        reporter.assert_not_called()
        assert await store.snapshot() == before, "The failed transaction rolls back."


@pytest.mark.asyncio
async def test_missing_collector_names_initialization_step(tmp_path: Path) -> None:
    """Identify the missing workspace and the step that should seed it."""
    async with opened_store(tmp_path) as store:
        peer = store.journal("peer")
        async with peer.engine.connect() as connection:
            with pytest.raises(
                MissingHealthError, match=r"missing-workspace.*Store.initialize"
            ):
                await require_collector(connection, "missing-workspace")


@pytest.mark.parametrize(
    ("provider", "target"),
    [("lody-default", "collector"), ("lody", "source"), ("peer", "source")],
)
def test_receipt_target_uses_only_the_primary_binding(
    provider: str, target: str
) -> None:
    """A similar provider name grants no ownership over the shared heartbeat."""
    assert receipt_target(provider) == target, "Route by the exact registered owner."


@pytest.mark.parametrize(
    ("requested", "previous", "should_disable"),
    [
        ("original", "following", False),
        ("original", "disabled", False),
        ("other", "following", True),
        ("other", "disabled", False),
    ],
)
def test_only_a_new_conflict_disables_the_attachment(
    requested: str, previous: str, *, should_disable: bool
) -> None:
    """A repeated conflict cannot retire the same generation twice."""
    report = conflict_report("original", requested, previous)
    expected = (
        HealthReport(
            "disabled", "Source disabled because the configured workspace changed."
        )
        if should_disable
        else None
    )
    assert report == expected, "Preserve the binding and redact both workspaces."


@pytest.mark.asyncio
async def test_finish_event_only_writes_the_supplied_projection() -> None:
    """A generation field must never trigger another workspace or source query."""
    connection = mock.AsyncMock()
    connection.execute.return_value = mock.MagicMock()
    await finish_event(connection, 42, {"generation": 1, "sources": []})
    connection.scalar.assert_not_awaited()
    connection.execute.assert_awaited_once()
    statement = connection.execute.await_args.args[0]
    assert statement.is_update, "Only attach the completed projection."


@pytest.mark.asyncio
async def test_each_health_event_freezes_its_own_source_view(tmp_path: Path) -> None:
    """Compare every stored health projection with its contemporaneous snapshot."""
    async with opened_store(tmp_path) as store:
        peer = store.journal("peer")
        generation = await peer.begin_generation()
        expected = [(await store.snapshot())["collector"]]
        primary = await store.begin_generation()
        expected.append((await store.snapshot())["collector"])
        await store.health("following", primary)
        expected.append((await store.snapshot())["collector"])
        ready = msgspec.structs.replace(envelope(1), type="ready", session_id=None)
        await peer.ingest(ready, generation)
        expected.append((await store.snapshot())["collector"])
        await peer.health("stopped", generation)
        expected.append((await store.snapshot())["collector"])
        events = await store.events(0)
    assert [event["projection"] for event in events] == expected, (
        "Replay must retain the peer phase at each cursor, including primary events."
    )


@pytest.mark.asyncio
async def test_absent_attachment_is_not_a_writable_generation(tmp_path: Path) -> None:
    """A missing peer can be queried, but commands cannot invent its binding."""
    identity = ("w1", "absent")
    async with opened_store(tmp_path) as store:
        peer = store.journal("peer")
        await peer.begin_generation()
        async with peer.engine.begin() as connection:
            before = await _rows(connection)
            assert await read_attachment(connection, identity) is None, "No peer."
            with pytest.raises(MissingHealthError, match="Missing source attachment"):
                await require_attachment(connection, identity)
            with pytest.raises(MissingHealthError, match="Missing source attachment"):
                await update_source(connection, identity, HealthReport("following"))
            with pytest.raises(MissingHealthError, match="missing source attachment"):
                await disable_conflict(connection, identity, HealthReport("disabled"))
            assert await _rows(connection) == before, "Leave all stored facts intact."


@pytest.mark.asyncio
async def test_missing_collector_rolls_back_peer_start(tmp_path: Path) -> None:
    """A missing prerequisite aborts both peer registration and journal insertion."""
    async with opened_store(tmp_path) as store:
        peer = store.journal("peer")
        async with peer.engine.begin() as connection:
            await connection.execute(collector_state.delete())
            assert await read_collector_row(connection, "w1") is None, "Report absence."
            before = await _rows(connection)
        with pytest.raises(MissingHealthError, match=r"Store\.initialize"):
            await peer.begin_generation()
        async with peer.engine.connect() as connection:
            assert await _rows(connection) == before, (
                "Roll back the entire transaction."
            )
