"""Exercise storage failures and private diagnostics across owner-scoped reads."""

import logging
import typing as typ
from unittest import mock

import msgspec
import pytest
from falcon import testing
from read_count_assertions import counted_reads
from sqlalchemy.exc import OperationalError
from storage_support import observed_session, opened_store
from test_owner_read_guards import _agent_reads
from test_session_reads import _owner_row, _pending_legacy_activity

from ishiban import diagnostics
from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.diagnostics import identity_tag
from ishiban.domain import AgentDetails, SessionShowMetadata
from ishiban.observation import ProtocolError
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_reads import (
    ReadCapabilities,
    ReadOperations,
    ReadStatus,
    SessionReads,
)
from ishiban.storage.session_queries import session_queries

if typ.TYPE_CHECKING:
    from pathlib import Path


_TAGS = (
    f"provider_tag={identity_tag('local')} workspace_tag={identity_tag('remote')} "
    f"session_tag={identity_tag('s1')}"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["initial_generation", "generation", "projection"])
async def test_agent_storage_failure_preserves_identity(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    """A failed validation cannot publish unconfirmed metadata or abort the request."""
    reader = mock.AsyncMock(return_value=AgentDetails("private-agent"))
    sources = ApiReaders(
        providers={("local", "remote"): ReadCapabilities(agent=reader)}
    )
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        caplog.clear()
        fault = OperationalError("private SQL", {}, Exception("private payload"))
        if failure == "projection":
            patch = mock.patch.object(
                store,
                "session_projection",
                side_effect=[await store.session_projection(public), fault],
            )
        else:
            patch = mock.patch.object(
                store,
                "current_generation",
                side_effect=[fault] if failure == "initial_generation" else [1, fault],
            )
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            with patch, counted_reads("session_read.unavailable"):
                response = await api.simulate_get(f"/api/v1/sessions/{public}/agent")
        assert response.status_code == 200, "Preserve the known session."
        identity = {"workspaceId": "w1", "sessionId": public}
        expected_frame = {
            **identity,
            "agent": None,
            "lastEventId": row.event_revision,
            "outcome": "unavailable",
        }
        assert response.json == expected_frame, (
            "Discard metadata when unable to confirm its evidence."
        )
    assert reader.await_count == int(failure != "initial_generation"), (
        "Fence both sides."
    )
    expected = f"operation=session_read category=storage error=OperationalError {_TAGS}"
    assert caplog.messages == [expected], "Report the error class and tagged owner."
    assert caplog.records[0].exc_info is None, "SQL parameters must stay private."


@pytest.mark.asyncio
async def test_discarded_agent_after_reconnect(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Explain a generation change without logging the rejected agent."""
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        caplog.clear()
        agent = mock.AsyncMock(return_value=AgentDetails("private-agent"))
        reads = _agent_reads(store, agent)
        with (
            counted_reads("session_read.stale"),
            caplog.at_level(logging.DEBUG, logger="ishiban.session_reads"),
            mock.patch.object(store, "current_generation", side_effect=[1, 2]),
        ):
            result = await reads.lookup(
                public, row, lambda ports: ports.agent, show=True
            )
    assert result.status == ReadStatus.STALE, "Discard the superseded result."
    (warning,) = caplog.messages
    assert "category=stale reason=generation" in warning, "Explain the discard."
    assert "private-agent" not in warning, "Never log the payload."


@pytest.mark.asyncio
async def test_sidecar_reports_failed_generation_and_revision(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Distinguish a legacy reconnect from a delayed older cache revision."""
    async with opened_store(tmp_path) as store:
        _, pending = await _pending_legacy_activity(store)
        await store.begin_generation()
        with (
            counted_reads(
                "activity_cache.stale_generation",
                "activity_cache.accepted",
                "activity_cache.stale_revision",
            ),
            caplog.at_level(logging.DEBUG, logger="ishiban.storage.activity_cache"),
        ):
            assert await store.remember_activity(pending) is None, (
                "Reject the reconnect."
            )
            assert await store._activity_cache.remember(pending), (
                "Seed an accepted revision."
            )
            assert not await store._activity_cache.remember({
                **pending,
                "lastEventId": 0,
            }), "Reject the older sidecar revision."
    tag = identity_tag("s1")
    assert caplog.messages == [
        f"operation=activity_cache.remember category={reason} session_tag={tag}"
        for reason in ("stale_generation", "stale_revision")
    ], "Name both rejection reasons without disclosing the session."


@pytest.mark.asyncio
async def test_provider_deadline_differs_from_unsupported_operation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An adapter timeout is also an OSError but warrants its own diagnostic."""
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        caplog.clear()
        slow = mock.AsyncMock(side_effect=TimeoutError("private endpoint"))
        reads = _agent_reads(store, slow)
        with (
            counted_reads("session_read.unavailable", "session_read.deadline"),
            caplog.at_level(logging.DEBUG, logger="ishiban.session_reads"),
        ):
            unavailable = await reads.lookup(
                public, row, lambda ports: ports.agent, show=True
            )
            unsupported = await reads.lookup(
                public, row, lambda ports: ports.recency, show=True
            )
    assert unavailable.status == ReadStatus.UNAVAILABLE, "A deadline is a failure."
    assert unsupported.status == ReadStatus.UNSUPPORTED, "Recency is optional."
    deadline, absent = caplog.records
    assert deadline.levelno == logging.WARNING, "Warn on provider timeouts."
    assert "category=deadline" in deadline.message, "Report the deadline."
    assert absent.levelno == logging.DEBUG, "Stay quiet at normal levels."
    assert "category=unsupported" in absent.message, "Distinguish optional reads."
    assert "private endpoint" not in caplog.text, "Keep provider errors private."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "category"),
    [(OSError, "cli"), (ProtocolError, "protocol"), (msgspec.DecodeError, "protocol")],
)
async def test_reader_failure_category(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
    category: str,
) -> None:
    """A failed adapter reveals its failure category without exposing the payload."""
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        caplog.clear()
        reader = mock.AsyncMock(side_effect=error("private endpoint"))
        reads = _agent_reads(store, reader)
        result = await reads.lookup(public, row, lambda ports: ports.agent, show=True)
    assert result.status == ReadStatus.UNAVAILABLE, "Keep failed reads unavailable."
    (warning,) = caplog.records
    assert warning.levelno == logging.WARNING, "Warn once about the provider failure."
    assert warning.message == f"operation=session_read category={category} {_TAGS}", (
        "Report only the fixed category and pseudonymous tags."
    )
    assert "private endpoint" not in caplog.text, "Suppress exception details."


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["provider_unavailable", "missing_generation"])
async def test_unavailable_owner_precondition(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, category: str
) -> None:
    """Diagnose absent wiring or generation without treating either as an outage."""
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        caplog.clear()
        reader = mock.AsyncMock()
        reads = (
            SessionReads(session_queries(store), {}, events=READ_EVENTS)
            if category == "provider_unavailable"
            else _agent_reads(store, reader)
        )
        extra = (
            ["session_read.provider_unavailable"]
            if category == "provider_unavailable"
            else []
        )
        with (
            counted_reads("session_read.unavailable", *extra),
            caplog.at_level(logging.DEBUG, logger="ishiban.session_reads"),
            mock.patch.object(store, "current_generation", return_value=None),
        ):
            result = await reads.lookup(
                public, row, lambda ports: ports.agent, show=True
            )
    reader.assert_not_awaited()
    assert result.status == ReadStatus.UNAVAILABLE, "No fallback to another owner."
    (record,) = caplog.records
    assert record.levelno == logging.DEBUG, "Stay quiet at normal levels."
    assert record.message == f"operation=session_read category={category} {_TAGS}", (
        "Explain why the selected owner could not be read."
    )


@pytest.mark.asyncio
async def test_invalid_history_differs_from_an_absent_response(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Invalid metadata warrants a private diagnostic while a null reply does not."""
    invalid = SessionShowMetadata("s1", "private agent", None, "private timestamp")
    ports = ReadCapabilities(recency=mock.AsyncMock(side_effect=[invalid, None]))
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        caplog.clear()
        reads = SessionReads(
            session_queries(store), {("local", "remote"): ports}, events=READ_EVENTS
        )
        with (
            counted_reads("session_read.unavailable", "session_read.unavailable"),
            caplog.at_level(logging.DEBUG, logger="ishiban.session_reads"),
        ):
            rejected = await reads.lookup(
                public, row, lambda reader: reader.recency, show=True
            )
            assert rejected.status == ReadStatus.UNAVAILABLE, "Reject invalid metadata."
            (record,) = caplog.records
            assert record.levelno == logging.DEBUG, "Avoid an outage warning."
            assert (
                record.message
                == f"operation=session_read category=invalid_payload {_TAGS}"
            ), "Report only the fixed rejection category and owner tags."
            assert "private" not in caplog.text, "Keep the payload private."
            caplog.clear()
            absent = await reads.lookup(
                public, row, lambda reader: reader.recency, show=True
            )
            assert absent.status == ReadStatus.UNAVAILABLE, "Preserve null semantics."
            assert not caplog.records, "A null response is not malformed."


@pytest.mark.asyncio
async def test_activity_uses_injected_read_operations(tmp_path: Path) -> None:
    """Owner selection and fencing surround a bounded read before ID translation."""
    defaults = ReadOperations()
    resolve = mock.AsyncMock(wraps=defaults.resolve_owner)
    bounded = mock.Mock(wraps=defaults.bounded_read)
    check = mock.AsyncMock(wraps=defaults.check_fence)
    translate = mock.Mock(wraps=defaults.public_activity)
    operations = ReadOperations(
        resolve_owner=resolve,
        bounded_read=bounded,
        check_fence=check,
        public_activity=translate,
    )
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        reads = SessionReads(
            session_queries(store),
            {
                ("local", "remote"): ReadCapabilities(
                    activity=mock.AsyncMock(return_value=observed_session())
                )
            },
            operations=operations,
        )
        result = await reads.activity_result(public, row)
    resolve.assert_awaited_once_with(reads.queries, public, row)
    bounded.assert_called_once_with(reads.semaphore, reads.timeout)
    check.assert_awaited_once_with(mock.ANY, reads.queries)
    translate.assert_called_once_with(mock.ANY, public)
    assert result.status == ReadStatus.AVAILABLE, "Confirm a successful response."
    assert result.value is not None, "Admit the verified activity."
    assert result.value.session_id == public, (
        "Translate only the verified upstream identity."
    )


@pytest.mark.asyncio
async def test_generation_query_without_journal(tmp_path: Path) -> None:
    """An owner check cannot acquire a writer or advance its generation."""
    async with opened_store(tmp_path) as store:
        public, _ = await _owner_row(store)
        queries = session_queries(store)
        owner = await queries.owner(public)
        assert owner is not None, "Require a bound peer."
        with mock.patch.object(store, "journal", side_effect=AssertionError):
            assert await queries.generation(owner) == 1, "Read the peer generation."
            assert await queries.generation(owner) == 1, "Queries cannot advance it."


def test_read_outcomes_saturate_without_exposing_mutable_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A caller cannot reset a full bucket or introduce an identity label."""
    assert diagnostics.MAX_DIAGNOSTIC_COUNT == 2_147_483_647, "Bound all counts."
    snapshot = diagnostics.read_outcome_counts()
    limit = snapshot["session_read.stale"] + 1
    monkeypatch.setattr(diagnostics, "MAX_DIAGNOSTIC_COUNT", limit)
    snapshot.clear()
    with counted_reads("session_read.stale"):
        for _ in range(2):
            diagnostics.record_read_outcome("session_read.stale")
    with pytest.raises(KeyError):
        diagnostics.record_read_outcome(
            typ.cast("diagnostics.ReadOutcome", "private-id")
        )
    assert "private-id" not in diagnostics.read_outcome_counts(), (
        "Reject dynamic labels."
    )
