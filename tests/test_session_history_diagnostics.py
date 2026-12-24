"""Report history failures and cache decisions without private identities."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from diagnostic_assertions import assert_warning_contract
from falcon import testing
from read_count_assertions import counted_reads
from session_history_support import (
    child_reader,
    child_reads,
    request_history,
    visible_history,
)
from sqlalchemy.exc import OperationalError
from storage_support import as_snapshot, opened_store

from ishiban import session_history
from ishiban.api import create_app
from ishiban.diagnostics import identity_tag
from ishiban.domain import StorageUnavailableError
from ishiban.history_facts import TurnEvidence
from ishiban.lody_history import LodyHistoryReader
from ishiban.session_history import SessionHistoryReader
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.session_reads import SessionReads
from ishiban.storage import turn_evidence

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.history_facts import EvidenceLimit, SessionHistory

LOGGER_NAME = "ishiban.session_reads"
TAGS = f"workspace_tag={identity_tag('w1')} session_tag={identity_tag('child')}"


@pytest.mark.asyncio
async def test_unreadable_turn_evidence_is_an_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A database fault during the join returns 503 and changes no journal row."""
    monkeypatch.setattr(
        LodyHistoryReader,
        "read",
        mock.AsyncMock(return_value=visible_history("child", "Private prose")),
    )
    fault = OperationalError("SELECT private", {}, Exception("disk I/O error"))
    monkeypatch.setattr(
        turn_evidence, "read_turn_evidence", mock.AsyncMock(side_effect=fault)
    )
    async with opened_store(tmp_path) as store:
        await child_reader(store)
        before = as_snapshot(await store.snapshot())
        async with testing.ASGIConductor(create_app(store)) as api:
            caplog.clear()
            with counted_reads(
                "session_history.cache_miss", "turn_evidence.unavailable"
            ):
                result = await request_history(api, store, "child")
            after = as_snapshot(await store.snapshot())
    assert result.status_code == 503, "A storage fault is a temporary outage."
    assert "Private prose" not in result.text, "Publish no partial conversation."
    assert after == before, "Leave the journal alone."
    assert_warning_contract(
        caplog,
        [
            (
                LOGGER_NAME,
                (
                    "operation=turn_evidence category=storage "
                    f"error=OperationalError {TAGS}"
                ),
            )
        ],
        secrets=("Private prose", "SELECT private", "disk I/O error"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limit", [None, "empty_scope", "oversize", "incomplete", "ambiguous"]
)
async def test_evidence_limits_are_counted_without_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    limit: EvidenceLimit | None,
) -> None:
    """The route reports a limited join once, naming only its category."""
    monkeypatch.setattr(
        LodyHistoryReader,
        "read",
        mock.AsyncMock(return_value=visible_history("child", "Private prose")),
    )
    evidence = TurnEvidence({}, ["private-turn"], limit)
    monkeypatch.setattr(
        turn_evidence, "read_turn_evidence", mock.AsyncMock(return_value=evidence)
    )
    reported = [] if limit is None else [limit]
    labels = [f"turn_evidence.{name}" for name in reported]
    caplog.set_level("DEBUG", logger=LOGGER_NAME)
    async with opened_store(tmp_path) as store:
        await child_reader(store)
        async with testing.ASGIConductor(create_app(store)) as api:
            caplog.clear()
            with counted_reads("session_history.cache_miss", *labels):
                result = await request_history(api, store, "child")
    assert result.json["undecoratedTurnIds"] == ["private-turn"], (
        "A limit must still tell the browser which IDs to leave alone."
    )
    messages = [
        record.getMessage() for record in caplog.records if record.name == LOGGER_NAME
    ]
    assert messages == [
        f"operation=turn_evidence category={name}" for name in reported
    ], "Name only the category."


async def _fail_selection(reader: SessionHistoryReader) -> ReadStatus:
    """Lose storage before the selected revision can be checked.

    Returns
    -------
    ReadStatus
        The read's reported status.
    """
    return (await reader.read("child", 1)).status


async def _fail_confirmation(reader: SessionHistoryReader) -> ReadStatus:
    """Lose storage after other evidence has been joined.

    Returns
    -------
    ReadStatus
        The confirmation's reported status.
    """
    original = ReadResult(ReadStatus.EMPTY, 1)
    return (await reader.confirm("child", 1, original)).status


@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", [_fail_selection, _fail_confirmation])
async def test_storage_faults_are_reported_once(
    attempt: cabc.Callable[[SessionHistoryReader], cabc.Awaitable[ReadStatus]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Both selection checks report the fault that they absorb."""
    queries = mock.Mock(workspace_id="w1")
    queries.projection = mock.AsyncMock(side_effect=StorageUnavailableError)
    reader = SessionHistoryReader(SessionReads(queries, {}, events=READ_EVENTS))
    with counted_reads("session_history.unavailable"):
        status = await attempt(reader)
    assert status == ReadStatus.UNAVAILABLE, "Keep the outage explicit."
    assert_warning_contract(
        caplog,
        [
            (
                LOGGER_NAME,
                (
                    "operation=session_history category=storage "
                    f"error=StorageUnavailableError {TAGS}"
                ),
            )
        ],
        secrets=("child",),
    )


@pytest.mark.asyncio
async def test_missed_deadline_is_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A read that cannot finish in time is counted as unavailable and late."""

    async def stall(_session_id: str, _revision: int) -> SessionHistory:
        """Never answer within the deadline.

        Returns
        -------
        SessionHistory
            Not reached.
        """
        await asyncio.Event().wait()
        return visible_history("child")

    async with opened_store(tmp_path) as store:
        reads, revision = await child_reads(store, stall, events=READ_EVENTS)
        # The owner read starts its equal deadline later, so the outer one wins.
        reader = SessionHistoryReader(reads, deadline_seconds=0.05)
        caplog.clear()
        with counted_reads(
            "session_history.cache_miss",
            "session_history.unavailable",
            "session_history.deadline",
        ):
            result = await reader.read("child", revision)
    assert result.reason == "deadline", "Name the missed deadline."
    assert_warning_contract(
        caplog,
        [(LOGGER_NAME, f"operation=session_history category=deadline {TAGS}")],
        secrets=("child",),
    )


@pytest.mark.asyncio
async def test_cache_decisions_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Misses, reuse, displacement and stale selections stay distinguishable."""
    monkeypatch.setattr(session_history, "_CAPACITY", 1)
    load = mock.AsyncMock(return_value=visible_history("child", "Reply"))
    async with opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, load, events=READ_EVENTS)
        before = as_snapshot(await store.snapshot())
        with counted_reads("session_history.cache_miss"):
            result = await reader.read("child", revision)
        with counted_reads("session_history.cache_hit"):
            await reader.read("child", revision)
        assert as_snapshot(await store.snapshot()) == before, (
            "A cached query fills only the worker's memory, never the journal."
        )
        with counted_reads("session_history.stale"):
            await reader.read("child", revision + 1)
        other = session_history.HistoryKey("other", revision)
        with counted_reads("session_history.cache_evicted"):
            reader._remember(other, result)
        with counted_reads():
            reader.forget("other", revision)
        assert not reader._recent, "Forgetting a selection releases its text."
        assert not reader._expiry_timers, "No timer may outlive its entry."
