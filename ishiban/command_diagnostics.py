"""Own diagnostic output for the lifetime of one command.

``ishiban.cli`` wraps ``collect`` and ``serve`` in :func:`owned_stderr_handler`.
``ishiban.diagnostics`` owns the loggers, their levels and the handler's
construction. This module decides when the handler starts, how long shutdown may
wait for a slow reader, and what SIGTERM does meanwhile. Keep those process-wide
effects here, and never import this module from a module that only logs.
"""

import contextlib
import os
import signal
import threading
import time
import typing as typ

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_LAST_FLUSH_SECONDS = 5.0
_FLUSH_RETRY_SECONDS = 0.05
_REPORT_SECONDS = 0.5
_STDERR = 2


def shut_down(
    handler: diagnostics.StderrHandler,
    *,
    clock: cabc.Callable[[], float] = time.monotonic,
    sleep: cabc.Callable[[float], object] = time.sleep,
) -> bool:
    """Write the accepted diagnostics, then close ``handler``.

    One Femtologging flush gives up after two seconds, so repeat it while a
    slow reader catches up. Start no flush after five seconds. That flush and
    the close can add two seconds and one second, so this returns within about
    eight seconds. A stalled reader must not hang the process. For example, a
    pager that pauses for three seconds still receives every record.

    Parameters
    ----------
    handler : diagnostics.StderrHandler
        The handler returned by ``diagnostics.install_stderr_handler``.
    clock : collections.abc.Callable
        Monotonic seconds, which a test can control.
    sleep : collections.abc.Callable
        Waits between two flushes.

    Returns
    -------
    bool
        Whether a flush confirmed every accepted record. ``False`` means that
        records may be lost.
    """
    root = diagnostics.get_logger("root")
    deadline = clock() + _LAST_FLUSH_SECONDS
    try:
        while not root.flush_handlers():
            # A handler that fails at once must not turn this into a busy loop.
            sleep(_FLUSH_RETRY_SECONDS)
            # Check after the pause, so that no flush starts past the deadline.
            if clock() >= deadline:
                return False
        return True
    finally:
        root.remove_handler(handler)
        handler.close()


def report_abandoned_records(elapsed_ms: int, descriptor: int = _STDERR) -> None:
    """Say that shutdown gave up, without waiting for a stalled reader.

    Write to the descriptor directly, because the handler is closed. A full pipe
    blocks its writer, so a daemon thread writes and this waits for at most half
    a second. If the reader never makes room, this record is lost as well.

    For example, ``report_abandoned_records(5050)`` writes one line that ends
    with ``reason=deadline elapsed_ms=5050``.
    """
    line = (
        "ishiban.command_diagnostics [WARN] Diagnostic records abandoned at "
        f"shutdown reason=deadline elapsed_ms={elapsed_ms}\n"
    )

    def write() -> None:
        """Ignore a closed descriptor, because nothing can report it."""
        with contextlib.suppress(OSError):
            os.write(descriptor, line.encode())

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    writer.join(_REPORT_SECONDS)


def _finish(handler: diagnostics.StderrHandler) -> None:
    """Close the handler, and report records that nobody read in time."""
    started = time.monotonic()
    if not shut_down(handler):
        report_abandoned_records(round((time.monotonic() - started) * 1000))


@contextlib.contextmanager
def owned_stderr_handler() -> cabc.Iterator[None]:
    """Report diagnostics to standard error while one command runs.

    Apply the level policy, then flush and close the handler on every exit.
    For example, ``with owned_stderr_handler(): uvicorn.run(app)`` covers a
    failed startup, a normal return and SIGTERM.

    Uvicorn stops gracefully on SIGTERM and then sends the signal again. The
    default action would end the process before ``finally`` runs, so close the
    handler first and leave the signal to end the process with its own status.
    Leave an ignored signal, or another owner's handler, alone.

    Yields
    ------
    None
        Control while the command's records reach standard error.
    """
    diagnostics.configure_levels()
    handler = diagnostics.install_stderr_handler()
    is_owner = signal.getsignal(signal.SIGTERM) is signal.SIG_DFL

    def close_then_stop(number: int, _frame: object) -> None:
        """Write the queued records before the default action ends the process."""
        # A second signal ends the process at once, even while this one waits.
        signal.signal(number, signal.SIG_DFL)
        _finish(handler)
        signal.raise_signal(number)

    if is_owner:
        signal.signal(signal.SIGTERM, close_then_stop)
    try:
        yield
    finally:
        if is_owner:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
        _finish(handler)
