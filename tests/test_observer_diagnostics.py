"""Lody diagnostic lines are reported, bounded and kept out of the journal."""

import asyncio
import json
import sqlite3
import typing as typ

import pytest
from diagnostic_assertions import assert_warning_contract, drain
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy.exc import OperationalError
from storage_support import opened_store
from test_collector_upstream_backoff import _refusing_ports

from ishiban.collector import Collector, CollectorOptions
from ishiban.diagnostics import source_failure_category
from ishiban.observer_diagnostics import (
    RECORD_INTERVAL_SECONDS,
    ObserverErrorRecorder,
    ObserverKind,
    StoreHealth,
    UpstreamObserverError,
    map_source_failure,
    observer_error_summary,
)
from ishiban.protocol import MAX_LINE_BYTES, ProtocolError

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store

RATE_LIMITED = json.dumps({
    "type": "error",
    "error": 'Streams sync failed: server_error ({"requestId":"r-1","status":429})',
}).encode()
HEADLINE = "Lody observer error: Streams sync failed: server_error (HTTP 429)"


class _HealthLog:
    """A store double recording health writes, optionally failing them.

    The real ``StoreHealth`` adapter wraps this, so the tests exercise the
    production port translation rather than a parallel test-only contract.
    """

    def __init__(self) -> None:
        """Start with no writes and storage available."""
        self.writes: list[tuple[str, int, str | None]] = []
        self.is_unavailable = False

    async def health(self, state: str, generation: int, error: str | None) -> int:
        """Record one health write, or fail it like a lost database.

        Returns
        -------
        int
            A cursor after the recorded writes.

        Raises
        ------
        OperationalError
            When storage is configured as unavailable.
        """
        if self.is_unavailable:
            raise OperationalError("health", {}, sqlite3.OperationalError())
        self.writes.append((state, generation, error))
        return len(self.writes)


def _recorder(log: _HealthLog, *readings: float) -> ObserverErrorRecorder:
    """Return a recorder for generation 7 whose clock yields ``readings``.

    Returns
    -------
    ObserverErrorRecorder
        A recorder reading one clock value per diagnostic.
    """
    store = typ.cast("Store", log)
    return ObserverErrorRecorder(StoreHealth(store, 7), 7, iter(readings).__next__)


def test_summary_keeps_only_the_headline() -> None:
    """Request identifiers in Lody's context never reach collector health."""
    summary = observer_error_summary(RATE_LIMITED)
    assert summary == HEADLINE, "Only headline and safe HTTP status are kept."


@pytest.mark.parametrize(
    ("context", "expected"),
    [
        pytest.param(
            {
                "code": "internal",
                "requestId": "req-secret-1",
                "roomId": "room-secret-2",
                "sessionId": "sess-secret-3",
                "url": "https://internal.example.test/ws",
                "streamsContext": {
                    "originalCode": "rate_limited",
                    "status": 429,
                    "message": "space egress rate limited",
                },
            },
            "Lody observer error: Streams sync failed: server_error "
            "(HTTP 429, rate_limited)",
            id="nested-429-rate-limited",
        ),
        pytest.param(
            {"streamsContext": {"status": 503, "originalCode": "server_error"}},
            "Lody observer error: Streams sync failed: server_error "
            "(HTTP 503, server_error)",
            id="nested-503-server-error",
        ),
        pytest.param(
            {
                "streamsContext": {
                    "status": 502,
                    "originalCode": "leaked_arbitrary_token_xyz",
                }
            },
            "Lody observer error: Streams sync failed: server_error (HTTP 502)",
            id="unrecognized-code-discarded",
        ),
        pytest.param(
            {"status": True, "originalCode": "https://secret.example"},
            "Lody observer error: Streams sync failed: server_error",
            id="bool-status-and-url-discarded",
        ),
        pytest.param(
            {
                "status": 429,
                "originalCode": "rate_limited",
                "streamsContext": {"status": 999, "originalCode": "unknown_code"},
            },
            (
                "Lody observer error: Streams sync failed: server_error "
                "(HTTP 429, rate_limited)"
            ),
            id="invalid-nested-falls-back-to-valid-top-level",
        ),
        pytest.param(
            {
                "status": 500,
                "originalCode": "server_error",
                "streamsContext": {"status": 429, "originalCode": "rate_limited"},
            },
            (
                "Lody observer error: Streams sync failed: server_error "
                "(HTTP 429, rate_limited)"
            ),
            id="valid-nested-wins-over-valid-top-level",
        ),
    ],
)
def test_summary_extracts_only_safe_classification(
    context: dict[str, object], expected: str
) -> None:
    """HTTP status and allowlisted codes stay; IDs, URLs and free text drop."""
    line = json.dumps({
        "type": "error",
        "error": f"Streams sync failed: server_error ({json.dumps(context)})",
    }).encode()
    assert observer_error_summary(line) == expected, (
        "Summary must match the exact allowlisted classification."
    )


@pytest.mark.parametrize(
    "suffix",
    [
        " ({not json})",
        " (plain text with requestId=secret)",
        " (" + json.dumps({"status": "429"}) + ")",
        " (" + json.dumps({"status": 999, "originalCode": "unknown_code"}) + ")",
        " (unclosed",
    ],
)
def test_summary_falls_back_on_malformed_context(suffix: str) -> None:
    """Malformed or non-matching context keeps only the safe bare headline."""
    line = json.dumps({
        "type": "error",
        "error": f"Streams sync failed: server_error{suffix}",
    }).encode()
    assert (
        observer_error_summary(line)
        == "Lody observer error: Streams sync failed: server_error"
    ), "Malformed context must fall back cleanly to the bare headline."


@pytest.mark.parametrize(
    "line",
    [
        b'{"version":1,"type":"error","error":"versioned"}',
        # An explicit null is a present version, not an absent one: only a
        # genuinely unversioned diagnostic may be absorbed.
        b'{"version":null,"type":"error","error":"null version"}',
        b'{"version":"1","type":"error","error":"string version"}',
        b'{"type":"snapshot","error":"not a diagnostic"}',
        b'{"type":"error"}',
        b"not json",
        pytest.param(
            b'{"type":"error","error":"' + b"x" * MAX_LINE_BYTES + b'"}',
            id="oversized-diagnostic",
        ),
    ],
)
def test_other_records_are_left_for_the_protocol_decoder(line: bytes) -> None:
    """Versioned, foreign or malformed records still face strict decoding."""
    assert observer_error_summary(line) is None, "Only Lody diagnostics qualify."


@given(message=st.text(max_size=2000))
def test_summary_is_bounded(message: str) -> None:
    """Any diagnostic text yields a short, single headline."""
    line = json.dumps({"type": "error", "error": message}).encode()
    summary = observer_error_summary(line)
    assert summary is not None, "Every unversioned error line is a diagnostic."
    assert len(summary) <= len("Lody observer error: ") + 200, "Summary is bounded."


def test_long_headline_makes_room_for_the_classification() -> None:
    """Shorten the headline, not the status and code that explain it."""
    context = json.dumps({"status": 429, "originalCode": "rate_limited"})
    line = json.dumps({"type": "error", "error": f"{'x' * 300} ({context})"}).encode()
    suffix = " (HTTP 429, rate_limited)"
    assert observer_error_summary(line) == (
        f"Lody observer error: {'x' * (200 - len(suffix))}{suffix}"
    ), "The bounded summary must end with the whole classification."


_STATUSES = st.one_of(
    st.none(), st.integers(100, 599), st.integers(-9999, 99), st.integers(600, 9999)
)
_CODES = st.sampled_from([None, "rate_limited", "server_error", "timeout", "s3cret"])


@given(
    headline=st.text(alphabet="abc :", min_size=1, max_size=400),
    statuses=st.tuples(_STATUSES, _STATUSES),
    codes=st.tuples(_CODES, _CODES),
)
def test_classification_prefers_the_nested_field_and_leaks_nothing(
    headline: str,
    statuses: tuple[int | None, int | None],
    codes: tuple[str | None, str | None],
) -> None:
    """Choose each field alone: nested when valid, then top level, then none."""
    fields = [
        {"status": status, "originalCode": code, "requestId": "S3CRET", "url": "S3CRET"}
        for status, code in zip(statuses, codes, strict=True)
    ]
    context = json.dumps({**fields[1], "streamsContext": fields[0]})
    line = json.dumps({"type": "error", "error": f"{headline} ({context})"}).encode()
    status = next((s for s in statuses if s is not None and 100 <= s <= 599), None)
    code = next((c for c in codes if c not in {None, "s3cret"}), None)
    parts = [f"HTTP {status}"] if status is not None else []
    parts += [code] if code is not None else []
    suffix = f" ({', '.join(parts)})" if parts else ""
    kept = headline.strip()[: 200 - len(suffix)].rstrip() or "unspecified"
    assert observer_error_summary(line) == f"Lody observer error: {kept}{suffix}", (
        "Report only the headline and the chosen classification."
    )


@pytest.mark.asyncio
async def test_health_is_recorded_at_most_once_a_minute() -> None:
    """A burst of room failures writes one health event per interval."""
    log = _HealthLog()
    recorder = _recorder(log, 0.0, RECORD_INTERVAL_SECONDS - 1, RECORD_INTERVAL_SECONDS)
    for state in ("connecting", "following", "following"):
        await recorder.record_summary(HEADLINE, state=state)
    assert [(state, error) for state, _, error in log.writes] == [
        ("connecting", HEADLINE),
        ("following", HEADLINE),
    ], "Health keeps the state its caller named and is written once per interval."
    assert {generation for _, generation, _ in log.writes} == {7}, (
        "Every diagnostic write names its own generation."
    )


def test_session_records_are_not_absorbed() -> None:
    """A v1 envelope passes through to the protocol decoder."""
    line = b'{"version":1,"type":"ready","streamId":"s","sequence":1}'
    assert observer_error_summary(line) is None, "Expected a versioned record."


@pytest.mark.asyncio
async def test_unavailable_storage_does_not_end_the_stream() -> None:
    """A failed diagnostic health write is logged, not raised."""
    log = _HealthLog()
    log.is_unavailable = True
    recorder = _recorder(log, 0.0)
    await recorder.record_summary(HEADLINE, state="following")
    assert recorder.last_summary == HEADLINE, "Keep the refusal despite storage loss."


@pytest.mark.asyncio
async def test_exit_after_a_lody_error_names_the_refusal() -> None:
    """An exit that follows an error record is an upstream refusal."""
    recorder = _recorder(_HealthLog(), 0.0)
    plain = recorder.exit_error(ObserverKind.INJECTED)
    assert type(plain) is ProtocolError, "A bare exit stays a plain protocol error."
    assert str(plain) == "Observer exited.", "A bare exit keeps its message."
    assert str(recorder.exit_error(ObserverKind.LODY)) == (
        "Observer exited; historical gaps cannot be replayed upstream."
    ), "Keep the replay warning specific to the Lody adapter."
    await recorder.record_summary(HEADLINE, state="following")
    refused = recorder.exit_error(ObserverKind.LODY)
    assert isinstance(refused, UpstreamObserverError), "Backoff must see the refusal."
    assert str(refused) == (
        "Lody observer error: Streams sync failed: server_error (HTTP 429); "
        "observer exited."
    ), "Collector health names Lody's headline and safe HTTP status."


def test_decode_distinguishes_a_missing_version_from_null() -> None:
    """The decode keeps a missing version distinguishable from an explicit null."""
    absent = observer_error_summary(b'{"type":"error","error":"x"}')
    explicit_null = observer_error_summary(
        b'{"version":null,"type":"error","error":"x"}'
    )
    assert absent == "Lody observer error: x", "A missing version stays a diagnostic."
    assert explicit_null is None, "An explicit null is a present version."


@pytest.mark.parametrize("name", ["socket\nprivate", "x" * 65])
@pytest.mark.asyncio
async def test_invalid_exception_class_names_are_redacted(
    caplog: pytest.LogCaptureFixture, name: str
) -> None:
    """A dynamically named error cannot smuggle private text into diagnostics."""
    failure = type(name, (OSError,), {})("private")
    assert source_failure_category(failure) == "Exception", "Reject unsafe labels."
    assert not caplog.records, "Classification alone must not emit warnings."
    reported, category = map_source_failure(failure, None)
    assert not caplog.records, "Mapping a failure must not log it."
    _recorder(_HealthLog()).log_source_failure(category)
    assert str(reported) == "Observer unavailable (Exception); reconnecting.", (
        "Report only bounded exception names."
    )
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.observer_diagnostics",
                "Observer source failed. error_class=Exception",
            )
        ],
        secrets=["private", name],
    )
    recorder = _recorder(_HealthLog(), 0.0)
    await recorder.record_summary(HEADLINE, state="following")
    refused, _ = map_source_failure(failure, recorder.last_summary)
    assert isinstance(refused, UpstreamObserverError), (
        "A malformed exception name must not mask a previous refusal."
    )


def test_protocol_mapping_is_pure_and_needs_no_observer_task(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Protocol-only failures do not produce duplicate transport warnings."""
    failure, category = map_source_failure(ProtocolError("invalid frame"), None)
    assert str(failure) == "invalid frame", "Retain the safe protocol error."
    assert category is None, "No transport failed."
    _recorder(_HealthLog()).log_source_failure(category)
    assert_warning_contract(caplog, [])


@pytest.mark.asyncio
async def test_pending_cancellation_wins_over_observer_refusal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Cancelling a refused attachment must not publish a teardown failure."""
    blocked = asyncio.Event()
    options = CollectorOptions(source_ports=_refusing_ports(blocked), github=False)
    async with opened_store(tmp_path) as store:
        worker = Collector.primary(store, "selector", options=options)
        worker.generation = await store.begin_generation()
        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            task = group.create_task(worker._follow())
            await blocked.wait()
            task.cancel()
        assert task.cancelled(), "Keep cancellation visible at the owner boundary."
    drain()
    assert caplog.messages == ["Rate limited; still following the observer."], (
        "Only the refusal was reported before cancellation."
    )
