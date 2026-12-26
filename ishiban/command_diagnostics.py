"""Own diagnostic output for the lifetime of one command.

``ishiban.cli`` wraps ``collect`` and ``serve`` in :func:`owned_stderr_handler`.
``ishiban.diagnostics`` owns the loggers, their levels and the handler's
construction, because the names and the queue belong to one policy.

This module decides three things: when the handler starts and closes, how long
shutdown may wait for a slow reader before it reports the loss, and what SIGTERM
does meanwhile. They stay together because they are one protocol. A signal can
start the last drain or arrive during it, and only the drain's end may release
the signal. Never import this module from a module that only logs.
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


def report_abandoned_records(
    elapsed_ms: int, dropped: int, *, descriptor: int = _STDERR
) -> None:
    """Say that shutdown gave up, without waiting for a stalled reader.

    Write to the descriptor directly, because the handler is closed. A full pipe
    blocks its writer, so a daemon thread writes and this waits for at most half
    a second. If the reader never makes room, this record is lost as well.

    ``dropped`` counts the records that a full queue refused earlier. Nobody can
    count the abandoned ones, because the closed handler does not say how many
    it still held. For example, ``report_abandoned_records(5050, 3)`` writes one
    line that ends with ``reason=deadline elapsed_ms=5050 dropped=3``.
    """
    line = (
        "ishiban.command_diagnostics [WARN] Diagnostic records abandoned at "
        f"shutdown reason=deadline elapsed_ms={elapsed_ms} dropped={dropped}\n"
    )

    def write() -> None:
        """Ignore a closed descriptor, because nothing can report it."""
        with contextlib.suppress(OSError):
            os.write(descriptor, line.encode())

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    writer.join(_REPORT_SECONDS)


def _finish(
    handler: diagnostics.StderrHandler,
    clock: cabc.Callable[[], float],
    descriptor: int,
) -> None:
    """Close the handler, and report records that nobody read in time."""
    started = clock()
    if not shut_down(handler, clock=clock):
        elapsed_ms = round((clock() - started) * 1000)
        # The handler sits on the root logger, which counts what its queue refused.
        dropped = diagnostics.get_logger("root").get_dropped()
        report_abandoned_records(elapsed_ms, dropped, descriptor=descriptor)


@contextlib.contextmanager
def _signal_after_drain() -> cabc.Iterator[None]:
    """Hold back one SIGTERM until the block ends, then let it end the process.

    A second signal ends the process at once.

    Yields
    ------
    None
        Control while the last drain runs.
    """
    pending = []

    def remember(number: int, _frame: object) -> None:
        """Note the first signal, and give the next one its default action."""
        signal.signal(number, signal.SIG_DFL)
        pending.append(number)

    signal.signal(signal.SIGTERM, remember)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        if pending:
            signal.raise_signal(signal.SIGTERM)


@contextlib.contextmanager
def owned_stderr_handler(
    *, clock: cabc.Callable[[], float] = time.monotonic, descriptor: int = _STDERR
) -> cabc.Iterator[None]:
    """Report diagnostics to standard error while one command runs.

    Apply the level policy, then flush and close the handler on every exit.
    For example, ``with owned_stderr_handler(): uvicorn.run(app)`` covers a
    failed startup, a normal return and SIGTERM.

    Uvicorn stops gracefully on SIGTERM and then sends the signal again. The
    default action would end the process before ``finally`` runs, so close the
    handler first and leave the signal to end the process with its own status.
    A first signal during the last drain waits for that drain. Leave an ignored
    signal, or another owner's handler, alone.

    Parameters
    ----------
    clock : collections.abc.Callable
        Monotonic seconds for the shutdown limit and its report.
    descriptor : int
        Where to report abandoned records, standard error by default.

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
        _finish(handler, clock, descriptor)
        signal.raise_signal(number)

    if is_owner:
        signal.signal(signal.SIGTERM, close_then_stop)
    try:
        yield
    finally:
        with _signal_after_drain() if is_owner else contextlib.nullcontext():
            _finish(handler, clock, descriptor)
