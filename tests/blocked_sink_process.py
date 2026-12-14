"""Exercise the Femtologging boundary with a permanently stalled sink.

Run as a child by ``tests/test_diagnostics_process.py``. The child installs the
Ishiban boundary, attaches a Python handler whose ``handle`` never returns, and
emits a burst of diagnostics. It prints two markers to stdout: one once every
emit returned, and one after shutdown. Standard error carries the diagnostics
that the boundary itself writes, so the parent can prove the streams stay
separate and that logging never blocked the caller.

The script is small on purpose: it proves one contract, and the parent owns the
timing bounds and process cleanup.
"""

import sys
import threading

from ishiban import diagnostics


def _stall(stall: threading.Event, _logger: str, _level: str, _message: str) -> None:
    """Hold the dispatch worker until the process exits.

    Parameters
    ----------
    stall : threading.Event
        Never set in this child, so the handler blocks indefinitely.
    _logger, _level, _message : str
        Accepted for the Femtologging handler signature and ignored.
    """
    stall.wait()


def main() -> int:
    """Emit a burst against a stalled sink and report the two phases.

    Returns
    -------
    int
        Zero when both phases completed.

    Raises
    ------
    AssertionError
        If the blocking handler does not expose its stalled hooks.
    """
    stall = threading.Event()
    diagnostics.configure_levels()

    class _BlockingHandler:
        """A Python handler whose work never completes.

        Femtologging calls ``handle`` and ``flush`` by name on the instance. The
        callables are built here and bound to the instance attributes, so they
        are visibly constructed rather than dead methods a static checker cannot
        follow.
        """

        def __init__(self) -> None:
            """Bind the never-returning ``handle`` and the failing flush."""
            self.handle = _blocking_handle
            self.flush = _never_confirmed

    def _blocking_handle(logger: str, level: str, message: str) -> None:
        """Block forever, mimicking a sink that stops draining."""
        _stall(stall, logger, level, message)

    def _never_confirmed() -> bool:
        """Report failure so the flush barrier is not mistaken for success.

        Returns
        -------
        bool
            Always ``False``; the sink never confirms a flush.
        """
        return False

    handler = _BlockingHandler()
    # Read the wired callables once so the contract is checked here as well as
    # by Femtologging, and so a static checker sees them used. ``handle`` is not
    # called: it blocks by design.
    if not callable(handler.handle) or handler.flush() is not False:
        message = "the blocking handler must expose its stalled hooks"
        raise AssertionError(message)
    diagnostics.get_logger("root").add_handler(handler)

    count = 5_000
    for index in range(count):
        diagnostics.get_logger("ishiban.collector").warning(f"blocked {index}")
    # Reaching this line at all proves the caller never blocked.
    print(f"EMITTED {count}", flush=True)

    diagnostics.get_logger("root").flush_handlers()
    print("SHUTDOWN", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
