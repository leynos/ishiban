"""Exercise the Femtologging boundary with a permanently stalled sink.

Run as a child by ``tests/test_diagnostics_process.py``. The child installs the
Ishiban boundary exactly as the ``collect`` command does, attaches a second
Python handler whose ``handle`` never returns, and emits a burst of diagnostics.

It emits one probe warning through the boundary before attaching the stall, so
the parent can prove that a diagnostic reaches standard error, separate from the
stdout markers. It then prints two markers to stdout, ``EMITTED <n>`` once every
emit returned and ``SHUTDOWN`` after the flush, and shuts the boundary down.

A record emitted after the stalled handler takes the worker is never delivered:
the worker is stuck inside ``handle`` for good. That is the honest behaviour of
a permanently stalled sink, and the probe is emitted before the stall so the
separation check does not depend on it.
"""

import sys
import threading

from ishiban import command_diagnostics, diagnostics


def _never_confirmed() -> bool:
    """Report failure so the flush barrier is not mistaken for success.

    Returns
    -------
    bool
        Always ``False``; the sink never confirms a flush.
    """
    return False


def main() -> int:
    """Emit a burst against a stalled sink, then prove stderr still works.

    Returns
    -------
    int
        Zero when every phase completed.
    """
    stall = threading.Event()

    class _BlockingHandler:
        """A Python handler whose work never completes.

        Femtologging calls ``handle`` and ``flush`` by name on the instance. The
        callables are bound here rather than defined as methods, so a static
        checker sees them constructed for this object.
        """

        def __init__(self) -> None:
            """Bind the never-returning ``handle`` and the failing flush."""

            def block(_logger: str, _level: str, _message: str) -> None:
                """Hold the dispatch worker until the process exits."""
                stall.wait()

            # Femtologging looks these up by name on the instance; nothing in
            # this file calls ``handle`` because it blocks by design.
            self.handle = block
            self.flush = _never_confirmed
            # A no-op reference keeps linters from reading the bound callable as
            # dead while the process contract is "this attribute exists".
            _ = self.handle

    diagnostics.configure_levels()
    boundary_handler = diagnostics.install_stderr_handler()

    # Emit the separation probe before the stall takes the worker, so it is
    # delivered to the boundary's stderr handler and flushable below.
    diagnostics.get_logger("ishiban.collector").warning("boundary stderr probe")
    diagnostics.get_logger("root").flush_handlers()

    blocking = _BlockingHandler()
    diagnostics.get_logger("root").add_handler(blocking)

    count = 5_000
    for index in range(count):
        diagnostics.get_logger("ishiban.collector").warning(f"blocked {index}")
    # Reaching this line at all proves the caller never blocked.
    print(f"EMITTED {count}", flush=True)

    # The flush returns at its fixed deadline even though the worker is stuck.
    diagnostics.get_logger("root").flush_handlers()
    print("SHUTDOWN", flush=True)
    diagnostics.get_logger("root").remove_handler(blocking)
    command_diagnostics.shut_down(boundary_handler)
    return 0


if __name__ == "__main__":
    sys.exit(main())
