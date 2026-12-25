"""Wait for queued diagnostics, so that a captured log is complete."""

import time
import typing as typ

import pytest

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def drain(
    flush: cabc.Callable[[], bool],
    *,
    seconds: float = 10.0,
    clock: cabc.Callable[[], float] = time.monotonic,
) -> None:
    """Repeat a bounded flush until it succeeds, or fail the test.

    Femtologging gives up on one flush after two seconds, which a loaded host
    can exceed. For example, ``drain(root.flush_handlers)`` returns once each
    queued record reached its handler. An incomplete capture must not satisfy
    an assertion that expects no record.
    """
    deadline = clock() + seconds
    while not flush():
        if clock() >= deadline:
            pytest.fail("Diagnostics were not delivered, so the capture is incomplete.")
