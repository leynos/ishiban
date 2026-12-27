"""Prove when a command's diagnostic handler starts, stops and gives up."""

import contextlib
import os
import signal
import time
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban import cli, command_diagnostics, diagnostics
from ishiban.collector import Collector
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    import pathlib

    import cmd_mox


def test_installed_handler_reports_closed_after_shutdown() -> None:
    """The owning boundary can install a handler and close it idempotently."""
    handler = diagnostics.install_stderr_handler()
    try:
        is_delivered = command_diagnostics.shut_down(handler)
        assert is_delivered, "An idle handler has nothing to lose."
        # A closed handler rejects a second flush, which proves ``shut_down``
        # actually closed it rather than only detaching it.
        assert handler.flush() is False, (
            "Shutdown must close the handler, not merely detach it."
        )
    finally:
        # ``remove_handler`` already ran inside ``shut_down``; a second removal
        # is harmless and keeps the cleanup explicit.
        diagnostics.get_logger("root").remove_handler(handler)


@pytest.mark.asyncio
async def test_collect_owns_the_handler_before_the_store_opens(
    tmp_path: pathlib.Path, cmd_mox: cmd_mox.CmdMox
) -> None:
    """A warning from the opening store needs a handler to reach the operator."""
    cmd_mox.mock("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(stdout='{"ok":true,"workspaceId":"w1","sessions":[]}')
    trace = mock.Mock()
    owned = [
        (diagnostics, "install_stderr_handler"),
        (Store, "initialize"),
        (command_diagnostics, "shut_down"),
    ]
    with contextlib.ExitStack() as patches:
        for owner, name in owned:
            real = getattr(owner, name)
            spy = mock.create_autospec(real, side_effect=real)
            patches.enter_context(mock.patch.object(owner, name, spy))
            trace.attach_mock(spy, name)
        patches.enter_context(mock.patch.object(Collector, "run", mock.AsyncMock()))
        await cli.collect(
            directories=cli.CommandDirectories(state_directory=tmp_path / "state"),
            github=False,
        )
    order = [name for name, _, _ in trace.mock_calls]
    assert order == [name for _, name in owned], "Install, open, then shut down."


@given(
    failures=st.lists(st.floats(min_value=0.0, max_value=2.0), max_size=130),
    close_seconds=st.floats(min_value=0.0, max_value=1.0),
)
def test_shutdown_stops_at_success_or_the_deadline(
    failures: list[float], close_seconds: float
) -> None:
    """Femtologging bounds each step, so eight seconds bounds the whole.

    The generated list holds the length of each failed flush before the first
    success. A list that outlasts the deadline never reaches that success.
    """
    now = [0.0]
    starts = []

    def pass_time(seconds: float) -> None:
        """Advance the controlled clock."""
        now[0] += seconds

    def flush() -> bool:
        """Fail for as long as the generated list lasts.

        Returns
        -------
        bool
            Whether the reader has caught up.
        """
        starts.append(now[0])
        if len(starts) > len(failures):
            return True
        pass_time(failures[len(starts) - 1])
        return False

    root = mock.Mock(flush_handlers=flush)
    handler = mock.Mock(close=mock.Mock(side_effect=lambda: pass_time(close_seconds)))
    with mock.patch.object(diagnostics, "get_logger", return_value=root):
        is_delivered = command_diagnostics.shut_down(
            handler, clock=lambda: now[0], sleep=pass_time
        )
    assert max(starts) < 5.0, "Start no flush at or after five seconds."
    assert now[0] <= 8.05 + 1e-6, "Return within the documented limit."
    assert is_delivered == (len(starts) > len(failures)), "Report the real outcome."
    assert is_delivered or now[0] - close_seconds >= 5.0, "Give up no earlier."
    root.remove_handler.assert_called_once_with(handler)
    handler.close.assert_called_once_with()


def test_abandoned_records_are_reported_once() -> None:
    """The fixed line names its owner, the reason and the time spent."""
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as stream:
        try:
            command_diagnostics.report_abandoned_records(5050, 3, descriptor=writer)
        finally:
            os.close(writer)
        assert stream.read() == (
            b"ishiban.command_diagnostics [WARN] Diagnostic records abandoned at "
            b"shutdown reason=deadline elapsed_ms=5050 root_dispatch_dropped=3\n"
        ), "Explain the loss without quoting a record."


def test_reporting_abandoned_records_never_waits_for_a_reader() -> None:
    """A full pipe holds the line back, and the caller still returns."""
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as stream:
        os.set_blocking(writer, False)
        filled = os.write(writer, bytes(4 * 1024 * 1024))
        os.set_blocking(writer, True)
        started = time.monotonic()
        command_diagnostics.report_abandoned_records(5050, 3, descriptor=writer)
        elapsed = time.monotonic() - started
        assert elapsed < 3, "Wait for half a second, plus a loaded host's delay."
        stream.read(filled)
        assert stream.readline().endswith(b"root_dispatch_dropped=3\n"), "Resume later."
        os.close(writer)


@pytest.mark.parametrize("action", [signal.SIG_IGN, signal.default_int_handler])
def test_an_existing_termination_action_is_kept(action: signal.Handlers) -> None:
    """Closing the log for an ignored signal would silence a running server."""
    original = signal.signal(signal.SIGTERM, action)
    try:
        with command_diagnostics.owned_stderr_handler():
            assert signal.getsignal(signal.SIGTERM) is action, "Leave it alone."
        assert signal.getsignal(signal.SIGTERM) is action, "Restore nothing else."
    finally:
        signal.signal(signal.SIGTERM, original)


def test_the_default_termination_action_returns() -> None:
    """The owner replaces the default action only while it holds the handler."""
    original = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        with command_diagnostics.owned_stderr_handler():
            assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL, "Own it."
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL, "Give it back."
    finally:
        signal.signal(signal.SIGTERM, original)


def test_a_command_reports_abandonment_through_its_injected_edges() -> None:
    """The owner's own clock and descriptor reach the final report."""
    now = iter([0.0, 0.0, 5.0, 5.25])
    root = mock.Mock(flush_handlers=lambda: False, get_dropped=lambda: 7)
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as stream:
        with (
            mock.patch.object(diagnostics, "install_stderr_handler"),
            mock.patch.object(diagnostics, "get_logger", return_value=root),
            command_diagnostics.owned_stderr_handler(
                clock=lambda: next(now), descriptor=writer
            ),
        ):
            pass
        os.close(writer)
        assert stream.read().endswith(b"elapsed_ms=5250 root_dispatch_dropped=7\n"), (
            "Measure with the given clock and report root dispatch drops."
        )


def test_a_signal_during_the_last_drain_waits_for_it() -> None:
    """The first signal ends the process after one drain, the second at once."""
    original = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    remaining = []

    def interrupted(*_args: object, **_options: object) -> bool:
        """Receive the signal while the only drain runs.

        Returns
        -------
        bool
            Every record was written.
        """
        os.kill(os.getpid(), signal.SIGTERM)
        remaining.append(signal.getsignal(signal.SIGTERM))
        return True

    try:
        with (
            mock.patch.object(command_diagnostics, "shut_down", interrupted),
            mock.patch.object(signal, "raise_signal") as raised,
            command_diagnostics.owned_stderr_handler(),
        ):
            pass
    finally:
        signal.signal(signal.SIGTERM, original)
    assert remaining == [signal.SIG_DFL], "Drain once, and let a second signal end it."
    raised.assert_called_once_with(signal.SIGTERM)
