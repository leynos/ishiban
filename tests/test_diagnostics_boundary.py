"""Prove the Femtologging boundary's ownership, levels and handler lifecycle."""

import logging
import threading
import typing as typ
from unittest import mock

import conftest
import pytest
from diagnostic_drain import drain

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

COLLECTOR = "ishiban.collector"


def test_governed_loggers_cover_both_commands() -> None:
    """The policy names collector, serve and shared loggers alike."""
    governed = set(diagnostics.known_logger_names())
    expected = {COLLECTOR, "ishiban.studio_service", "ishiban.github_pr"}
    assert expected <= governed, "Both commands apply one level policy."


def test_configure_levels_preserves_collector_info_override() -> None:
    """The documented collector INFO override survives adoption."""
    diagnostics.configure_levels()

    assert diagnostics.get_logger(COLLECTOR).level == "INFO", (
        "The collector's summary is visible at INFO."
    )
    information = {
        COLLECTOR,
        "ishiban.activity_enrichment",
        "ishiban.collector_log",
        "ishiban.collector_roadmaps",
        "ishiban.event_log_api",
        "ishiban.quiet_polls",
        "ishiban.stale_active_reconciler",
    }
    # Femtologging renders the WARNING level as ``WARN``.
    for name in diagnostics.known_logger_names():
        expected = "INFO" if name in information else "WARN"
        assert diagnostics.get_logger(name).level == expected, name


def test_configure_levels_leaves_third_party_loggers_alone() -> None:
    """Standard-library loggers such as Uvicorn's are never configured here."""
    uvicorn_logger = logging.getLogger("uvicorn.error")
    before = uvicorn_logger.level

    diagnostics.configure_levels()

    assert uvicorn_logger.level == before, (
        "Femtologging configuration must not touch third-party stdlib loggers."
    )


def test_at_level_bridge_narrows_femtologging_capture(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A narrowed capture level governs emitted Femtologging records."""
    collector = diagnostics.get_logger(COLLECTOR)
    with caplog.at_level(logging.WARNING, logger=COLLECTOR):
        assert collector.warning("boundary warning") is not None, (
            "The WARNING record is at the narrowed level, so it is emitted."
        )
        assert collector.info("boundary info") is None, (
            "The INFO record is below the narrowed WARNING level."
        )
    diagnostics.get_logger("root").flush_handlers()
    messages = [record.getMessage() for record in caplog.records]
    assert messages == ["boundary warning"], (
        "Only the record at or above the narrowed level is captured once."
    )


def test_at_level_bridge_restores_levels_after_the_block(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The capture level restores the boundary's own collector level."""
    with caplog.at_level(logging.ERROR, logger=COLLECTOR):
        assert diagnostics.get_logger(COLLECTOR).level == "ERROR", (
            "Inside the block the bridge lowers the collector to ERROR."
        )
    assert diagnostics.get_logger(COLLECTOR).level == "INFO", (
        "The collector returns to its INFO override after the block."
    )


@pytest.fixture
def slow_capture(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> cabc.Iterator[pytest.LogCaptureFixture]:
    """Hold the dispatch worker until the bridge starts draining.

    Yields
    ------
    pytest.LogCaptureFixture
        Capture with a pending record released only by the drain.
    """
    handle = caplog.handler.handle
    pending = threading.Event()
    release = threading.Event()

    def slowly(record: logging.LogRecord) -> bool | logging.LogRecord:
        """Hold the record until the test reaches a capture boundary.

        Returns
        -------
        bool or logging.LogRecord
            The handler result, or False if the drain never arrived.
        """
        pending.set()
        if not release.wait(10):
            return False  # A missing drain must fail the delivery assertion.
        return handle(record)

    def release_and_drain(flush: cabc.Callable[[], bool]) -> None:
        """Prove a raw read would miss the queued record before releasing it."""
        assert pending.wait(5), "The worker must have received the probe."
        if not release.is_set():
            assert not caplog.handler.records, "An undrained read misses the probe."
            release.set()
        drain(flush)

    with monkeypatch.context() as patch:
        patch.setattr(caplog.handler, "handle", slowly)
        patch.setattr(conftest, "drain", release_and_drain)
        try:
            yield caplog
        finally:
            release.set()


def test_capture_cases_are_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drive two bridge lifetimes in order, even when xdist splits the suite."""
    first, second = (
        mock.Mock(spec=pytest.LogCaptureFixture),
        mock.Mock(spec=pytest.LogCaptureFixture),
    )
    logger = diagnostics.get_logger(COLLECTOR)
    for capture in (first, second):
        capture.handler = logging.NullHandler()
        capture.handler.handle = mock.Mock(return_value=True)
        with (
            monkeypatch.context() as patch,
            conftest.capture_diagnostics(capture, patch),
        ):
            capture.set_level(logging.ERROR, logger=COLLECTOR)
            assert logger.level == "ERROR", "Each case can change the level."
            logger.error("probe")
        assert logger.level == "INFO", "Teardown restores the collector policy."
    first.handler.handle.assert_called_once()
    second.handler.handle.assert_called_once()


def test_level_block_delivers_records_before_returning(
    slow_capture: pytest.LogCaptureFixture,
) -> None:
    """A slow delivery worker cannot hide a record from the next assertion."""
    name = "ishiban.activity_enrichment"
    with slow_capture.at_level(logging.INFO, logger=name):
        diagnostics.get_logger(name).info("probe")
    # Read the handler, because reading ``caplog`` would drain the queue itself.
    delivered = [record.getMessage() for record in slow_capture.handler.records]
    assert delivered == ["probe"], "Leaving the block delivers the record once."


@pytest.mark.parametrize("attribute", ["records", "messages", "record_tuples", "text"])
def test_every_capture_read_waits_for_queued_records(
    slow_capture: pytest.LogCaptureFixture, attribute: str
) -> None:
    """No explicit drain is needed before any kind of capture read."""
    diagnostics.get_logger("ishiban.studio_service").warning("probe")
    assert "probe" in str(getattr(slow_capture, attribute)), "Drain on read."


def test_records_of_one_phase_wait_for_delivery(
    slow_capture: pytest.LogCaptureFixture,
) -> None:
    """The phase query is a method, so it needs its own drain."""
    diagnostics.get_logger("ishiban.studio_service").warning("probe")
    messages = [record.getMessage() for record in slow_capture.get_records("call")]
    assert messages == ["probe"], "Drain before the phase query too."


def test_a_slow_flush_is_repeated() -> None:
    """One timed-out flush does not fail a test on a loaded host."""
    flush = mock.Mock(side_effect=[False, False, True])
    drain(flush, clock=lambda: 0.0)
    assert flush.call_count == 3, "Stop at the first complete delivery."


def test_an_undelivered_record_fails_the_test() -> None:
    """An incomplete capture must not pass an assertion of silence."""
    clock = mock.Mock(side_effect=[0.0, 5.0, 10.0])
    with pytest.raises(pytest.fail.Exception, match="not delivered"):
        drain(lambda: False, clock=clock)


def test_set_level_governs_femtologging_loggers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A test-long level reaches a record below the owned policy's level."""
    name = "ishiban.studio_roadmap"
    caplog.set_level(logging.DEBUG, logger=name)
    diagnostics.get_logger(name).debug("probe")
    assert caplog.record_tuples == [(name, logging.DEBUG, "probe")], "Capture it."
