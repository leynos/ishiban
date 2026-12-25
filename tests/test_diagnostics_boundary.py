"""Prove the Femtologging boundary's ownership, levels and handler lifecycle."""

import logging
import signal
import time
import typing as typ
from unittest import mock

import pytest
from diagnostic_drain import drain

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import pathlib

    import cmd_mox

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
    # Femtologging renders the WARNING level as ``WARN``.
    assert diagnostics.get_logger("ishiban.background_tasks").level == "WARN", (
        "Background diagnostics stay at the WARNING floor."
    )


def test_configure_levels_leaves_third_party_loggers_alone() -> None:
    """Standard-library loggers such as Uvicorn's are never configured here."""
    uvicorn_logger = logging.getLogger("uvicorn.error")
    before = uvicorn_logger.level

    diagnostics.configure_levels()

    assert uvicorn_logger.level == before, (
        "Femtologging configuration must not touch third-party stdlib loggers."
    )


def test_installed_handler_reports_closed_after_shutdown() -> None:
    """The owning boundary can install a handler and close it idempotently."""
    handler = diagnostics.install_stderr_handler()
    try:
        diagnostics.shut_down(handler)
        # A closed handler rejects a second flush, which proves ``shut_down``
        # actually closed it rather than only detaching it.
        assert handler.flush() is False, (
            "Shutdown must close the handler, not merely detach it."
        )
    finally:
        # ``remove_handler`` already ran inside ``shut_down``; a second removal
        # is harmless and keeps the cleanup explicit.
        diagnostics.get_logger("root").remove_handler(handler)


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


@pytest.mark.asyncio
async def test_collect_owns_handler_installation_and_shutdown(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: cmd_mox.CmdMox,
) -> None:
    """The collect command installs the handler and shuts it down on exit."""
    from unittest import mock

    from ishiban import cli
    from ishiban.collector import Collector

    cmd_mox.mock("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(stdout='{"ok":true,"workspaceId":"w1","sessions":[]}')
    order: list[str] = []
    real_install = diagnostics.install_stderr_handler
    real_shut_down = diagnostics.shut_down

    def install() -> object:
        """Record the install step, then delegate to the real one.

        Returns
        -------
        object
            Whatever the real installer returns.
        """
        order.append("install")
        return real_install()

    def shut_down(handler: object) -> None:
        """Record the shutdown step, then delegate to the real one."""
        order.append("shut_down")
        real_shut_down(handler)

    monkeypatch.setattr(diagnostics, "install_stderr_handler", install)
    monkeypatch.setattr(diagnostics, "shut_down", shut_down)
    monkeypatch.setattr(Collector, "run", mock.AsyncMock(return_value=None))

    await cli.collect(
        directories=cli.CommandDirectories(state_directory=tmp_path / "state"),
        github=False,
    )

    assert order == ["install", "shut_down"], (
        "The collect command installs the handler once and shuts it down after "
        "the collector finishes."
    )


@pytest.fixture
def slow_capture(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> pytest.LogCaptureFixture:
    """Delay delivery long enough to lose a record that is not drained.

    Returns
    -------
    pytest.LogCaptureFixture
        Capture whose handler lags behind the caller.
    """
    handle = caplog.handler.handle

    def slowly(record: logging.LogRecord) -> bool | logging.LogRecord:
        """Wait before delegating to the capture handler.

        Returns
        -------
        bool or logging.LogRecord
            The wrapped handler's result.
        """
        time.sleep(0.05)
        return handle(record)

    monkeypatch.setattr(caplog.handler, "handle", slowly)
    return caplog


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


@pytest.mark.parametrize("flush_seconds", [0.0, 0.31, 1.0, 1.62, 2.0])
def test_shutdown_waits_at_most_eight_seconds(
    monkeypatch: pytest.MonkeyPatch, flush_seconds: float
) -> None:
    """Failed flushes of any length end at the documented limit."""
    now = [0.0]
    starts = []

    def pass_time(seconds: float) -> bool:
        """Advance the clock and report a flush that timed out.

        Returns
        -------
        bool
            Always ``False``.
        """
        now[0] += seconds
        return False

    def flush() -> bool:
        """Record when one failing flush starts.

        Returns
        -------
        bool
            Always ``False``.
        """
        starts.append(now[0])
        return pass_time(flush_seconds)

    root = mock.Mock(flush_handlers=flush)
    handler = mock.Mock(close=mock.Mock(side_effect=lambda: pass_time(1.0)))
    clock = mock.Mock(monotonic=lambda: now[0], sleep=pass_time)
    monkeypatch.setattr(diagnostics, "get_logger", lambda _name: root)
    monkeypatch.setattr(diagnostics, "time", clock)
    diagnostics.shut_down(handler)
    monkeypatch.undo()
    handler.close.assert_called_once_with()
    assert max(starts) < 5.0, "Start no flush at or after five seconds."
    assert 6.0 <= now[0] <= 8.05, "Keep trying for five seconds, then close."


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


@pytest.mark.parametrize("action", [signal.SIG_IGN, signal.default_int_handler])
def test_an_existing_termination_action_is_kept(action: signal.Handlers) -> None:
    """Closing the log for an ignored signal would silence a running server."""
    original = signal.signal(signal.SIGTERM, action)
    try:
        with diagnostics.owned_stderr_handler():
            assert signal.getsignal(signal.SIGTERM) is action, "Leave it alone."
        assert signal.getsignal(signal.SIGTERM) is action, "Restore nothing else."
    finally:
        signal.signal(signal.SIGTERM, original)


def test_the_default_termination_action_returns() -> None:
    """The owner replaces the default action only while it holds the handler."""
    original = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        with diagnostics.owned_stderr_handler():
            assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL, "Own it."
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL, "Give it back."
    finally:
        signal.signal(signal.SIGTERM, original)
