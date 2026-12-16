"""Primitives shared by the diagnostic benchmark's path measurements.

This module holds the pieces that know nothing about which logging library is
being measured: the sentinel handlers, the stderr silencer, the latency
summaries, and the standard-library logger context manager. The measurements
that compare paths live in ``tools/diagnostics_benchmark_paths.py``.
"""

import contextlib
import logging
import os
import statistics
import sys
import tempfile
import time
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import threading

BURST_EMITS = 20_000
STALL_EMITS = 200_000
TICK_SECONDS = 0.001
RECONNECT_CYCLES = 2_000
RECONNECT_WARNINGS = 5

# The four allowlisted collector labels, so both paths format the same shape of
# message and neither gains an accidental advantage from a shorter string.
MESSAGES = (
    "Lody metadata unavailable category=capacity",
    "Lody metadata unavailable category=deadline",
    "Shared default branches unavailable category=storage",
    "PR target default branch unavailable category=fallback",
)


class BlockingHandler:
    """A handler whose work never returns, used to stall the dispatch worker."""

    def __init__(self, stall: threading.Event) -> None:
        """Remember the event whose set releases the stall."""
        self._stall = stall

    def handle(self, *_args: object) -> None:
        """Block until the measuring block releases the stall."""
        self._stall.wait()

    @staticmethod
    def flush() -> bool:
        """Report failure so a flush barrier is never mistaken for success.

        Returns
        -------
        bool
            Always ``False``.
        """
        return False


class CountHandler:
    """Count delivered records without formatting or writing anywhere."""

    def __init__(self) -> None:
        """Start the delivered-record count at zero."""
        self.count = 0

    def handle(self, *_args: object) -> None:
        """Record one delivery."""
        self.count += 1

    @staticmethod
    def flush() -> bool:
        """Report success; there is nothing to drain.

        Returns
        -------
        bool
            Always ``True``.
        """
        return True


class Discard:
    """Swallow text written to ``sys.stderr`` or a benchmark sink."""

    @staticmethod
    def write(text: str) -> int:
        """Discard the text.

        Returns
        -------
        int
            The discarded text's length.
        """
        return len(text)

    @staticmethod
    def flush() -> None:
        """Accept a flush without doing anything."""


@contextlib.contextmanager
def silenced_stderr() -> cabc.Iterator[None]:
    """Silence ``sys.stderr`` and file descriptor 2 for the block.

    A saturated Femtologging queue writes its own drop warnings straight to file
    descriptor 2, bypassing application loggers. Redirecting both the Python
    object and the descriptor keeps the measurement output readable without
    changing what the worker actually does.

    Yields
    ------
    None
        Control returns to the block with standard error silenced.
    """
    saved_stream = sys.stderr
    # Discard implements the write/flush surface stderr needs but is not a
    # TextIO, so ty cannot accept the replacement without this narrowing.
    sys.stderr = Discard()  # type: ignore[assignment]
    saved_fd = os.dup(2)
    with tempfile.TemporaryFile() as blank:
        os.dup2(blank.fileno(), 2)
        try:
            yield
        finally:
            os.dup2(saved_fd, 2)
            os.close(saved_fd)
            sys.stderr = saved_stream


def percentile(samples: list[float], fraction: float) -> float:
    """Return the nearest-rank percentile of ``samples``.

    Returns
    -------
    float
        The sample at ``fraction`` of the sorted series.
    """
    ordered = sorted(samples)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


def summarize(samples: list[float]) -> dict[str, float]:
    """Summarize a latency series in microseconds.

    Returns
    -------
    dict of str to float
        Median and tail percentiles in microseconds.
    """
    micros = [value * 1_000_000 for value in samples]
    return {
        "median_us": round(statistics.median(micros), 3),
        "p95_us": round(percentile(micros, 0.95), 3),
        "p99_us": round(percentile(micros, 0.99), 3),
        "max_us": round(max(micros), 3),
    }


def merge(rounds: list[dict[str, float]]) -> dict[str, float]:
    """Average each summary key across rounds.

    Returns
    -------
    dict of str to float
        Rounded means of the per-round medians and tails.
    """
    return {key: round(statistics.mean(r[key] for r in rounds), 3) for key in rounds[0]}


def measure_burst(emit: cabc.Callable[[str], object], count: int) -> list[float]:
    """Time ``count`` calls to ``emit``.

    Parameters
    ----------
    emit
        The one-argument warning callable to time.
    count
        How many calls to make.

    Returns
    -------
    list of float
        One elapsed time per call, in seconds.
    """
    samples = []
    for index in range(count):
        started = time.perf_counter()
        emit(MESSAGES[index % len(MESSAGES)])
        samples.append(time.perf_counter() - started)
    return samples


def emit_series(emit: cabc.Callable[[str], object], count: int) -> None:
    """Emit ``count`` allowlisted messages through ``emit`` without sampling.

    Parameters
    ----------
    emit
        The one-argument warning callable to drive.
    count
        How many calls to make.
    """
    for index in range(count):
        emit(MESSAGES[index % len(MESSAGES)])


class TextSink(typ.Protocol):
    """The write-and-flush surface a logging stream handler needs."""

    def write(self, text: str, /) -> int:
        """Write ``text`` and report how much was accepted."""
        ...

    def flush(self) -> None:
        """Push any buffered text to its destination."""
        ...


@contextlib.contextmanager
def stdlib_logger(
    name: str, sink: TextSink, level: int = logging.WARNING
) -> cabc.Iterator[logging.Logger]:
    """Configure a stdlib logger that formats records into ``sink``.

    Parameters
    ----------
    name
        The logger name; each measurement uses its own so they cannot interfere.
    sink
        Text stream the handler writes to.
    level
        Threshold the logger admits; a level above the emitted call suppresses
        the record before the handler sees it, which is the disabled case.

    Yields
    ------
    logging.Logger
        The configured logger, for the block to emit through.
    """
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(level)
    handler = logging.StreamHandler(sink)
    handler.setFormatter(logging.Formatter("%(name)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    try:
        yield logger
    finally:
        handler.flush()
        logger.handlers.clear()
