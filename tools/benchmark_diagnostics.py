"""Compare the stdlib and Femtologging diagnostic paths for the collector.

Run from the repository root with the project venv::

    .venv/bin/python tools/benchmark_diagnostics.py

The tool measures the things the adoption claims. First, the cost of one
diagnostic call on the calling thread, since that is what the collector pays
while it also reads Lody and writes SQLite. Second, whether a slow sink stalls
the caller or the event loop, which is the "logging does not stall collection"
claim stated directly.

Both paths emit the same allowlisted collector messages. The stdlib path uses a
``logging.Logger`` with a stream handler that formats and writes on the calling
thread, which is the true baseline. The Femtologging path uses
``ishiban.diagnostics``; its caller only enqueues, so a counting Python handler
captures delivery off the calling thread without overflowing the production
stderr queue.

Results are printed as one JSON object so a reviewer can copy the raw figures
into ``docs/postmortems/femtologging-v0-2-0-beta1-adoption.md``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import statistics
import sys
import tempfile
import threading
import time
import typing as typ

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import femtologging

REPETITIONS = 5
BURST_EMITS = 20_000
STALL_EMITS = 200_000
TICK_SECONDS = 0.001

_MESSAGES = (
    "Lody metadata unavailable category=capacity",
    "Lody metadata unavailable category=deadline",
    "Shared default branches unavailable category=storage",
    "PR target default branch unavailable category=fallback",
)


class _BlockingHandler:
    """A handler whose work never returns, used to stall the dispatch worker."""

    def __init__(self, stall: threading.Event) -> None:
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


class _CountHandler:
    """Count delivered records without formatting or writing anywhere."""

    def __init__(self) -> None:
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


class _Discard:
    """Swallow text written to ``sys.stderr`` during a measurement."""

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
def _silenced_stderr() -> cabc.Iterator[None]:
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
    sys.stderr = _Discard()  # type: ignore[assignment]
    saved_fd = os.dup(2)
    with tempfile.TemporaryFile() as blank:
        os.dup2(blank.fileno(), 2)
        try:
            yield
        finally:
            os.dup2(saved_fd, 2)
            os.close(saved_fd)
            sys.stderr = saved_stream


def _percentile(samples: list[float], fraction: float) -> float:
    """Return the nearest-rank percentile of ``samples``.

    Returns
    -------
    float
        The sample at ``fraction`` of the sorted series.
    """
    ordered = sorted(samples)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


def _summarize(samples: list[float]) -> dict[str, float]:
    """Summarize a latency series in microseconds.

    Returns
    -------
    dict of str to float
        Median and tail percentiles in microseconds.
    """
    micros = [value * 1_000_000 for value in samples]
    return {
        "median_us": round(statistics.median(micros), 3),
        "p95_us": round(_percentile(micros, 0.95), 3),
        "p99_us": round(_percentile(micros, 0.99), 3),
        "max_us": round(max(micros), 3),
    }


def _merge(rounds: list[dict[str, float]]) -> dict[str, float]:
    """Average each summary key across rounds.

    Returns
    -------
    dict of str to float
        Rounded means of the per-round medians and tails.
    """
    return {key: round(statistics.mean(r[key] for r in rounds), 3) for key in rounds[0]}


def _measure_burst(emit: cabc.Callable[[str], object], count: int) -> list[float]:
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
        emit(_MESSAGES[index % len(_MESSAGES)])
        samples.append(time.perf_counter() - started)
    return samples


def _time_stdlib(sink: typ.IO[str]) -> list[float]:
    """Time one burst of warnings through a standard-library logger.

    The handler formats and writes on the calling thread, which is the cost
    Femtologging moves off it, so this is the honest baseline.

    Returns
    -------
    list of float
        One elapsed time per message, in seconds.
    """
    logger = logging.getLogger("benchmark.stdlib")
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.WARNING)
    handler = logging.StreamHandler(sink)
    handler.setFormatter(logging.Formatter("%(name)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    try:
        return _measure_burst(logger.warning, BURST_EMITS)
    finally:
        handler.flush()
        logger.handlers.clear()


def _time_femtologging() -> list[float]:
    """Time one burst of warnings through the Ishiban boundary.

    The measured cost is what the caller pays: Femtologging enqueues the record
    and returns, and the shared worker calls the handler off the calling thread.

    Returns
    -------
    list of float
        One elapsed time per message, in seconds.
    """
    counter = _CountHandler()
    root = diagnostics.get_logger("root")
    root.add_handler(counter)
    diagnostics.get_logger("ishiban.collector").set_level("WARNING")
    try:
        collector = diagnostics.get_logger("ishiban.collector")
        return _measure_burst(collector.warning, BURST_EMITS)
    finally:
        root.flush_handlers()
        root.remove_handler(counter)


def _stalled_worker(
    stall: threading.Event,
) -> tuple[femtologging.FemtoLogger, _BlockingHandler]:
    """Attach a never-returning handler to the root and open the collector.

    The collector level is set explicitly rather than through
    ``diagnostics.configure_levels``, so the measurement does not depend on the
    production level policy and the stall shape matches the per-call rounds.

    Parameters
    ----------
    stall
        Event the blocking handler waits on until the caller releases it.

    Returns
    -------
    tuple
        The root logger and the blocking handler, for the caller to remove.
    """
    root = diagnostics.get_logger("root")
    blocking = _BlockingHandler(stall)
    root.add_handler(blocking)
    diagnostics.get_logger("ishiban.collector").set_level("WARNING")
    return root, blocking


def _stalled_caller() -> dict[str, float]:
    """Measure a burst against a sink that never drains.

    Returns
    -------
    dict of str to float
        Seconds for the burst and shutdown, and the dropped-record count.
    """
    stall = threading.Event()
    root, blocking = _stalled_worker(stall)
    collector = diagnostics.get_logger("ishiban.collector")
    before = root.get_dropped()
    with _silenced_stderr():
        try:
            started = time.perf_counter()
            for _ in range(STALL_EMITS):
                collector.warning(_MESSAGES[0])
            burst = time.perf_counter() - started
            started = time.perf_counter()
            root.flush_handlers()
            flush_seconds = time.perf_counter() - started
            # The blocked handler serves the root logger, so the root's shard
            # worker saturates and its drops are counted there.
            dropped = root.get_dropped() - before
        finally:
            root.remove_handler(blocking)
            stall.set()
    return {
        "burst_seconds": round(burst, 4),
        "flush_seconds": round(flush_seconds, 4),
        "dropped": float(dropped),
    }


async def _ticker(stop: asyncio.Event, overshoots: list[float]) -> None:
    """Record how far each 1 ms wake-up overshoots while ``stop`` is clear."""
    while not stop.is_set():
        started = time.perf_counter()
        await asyncio.sleep(TICK_SECONDS)
        overshoots.append((time.perf_counter() - started - TICK_SECONDS) * 1_000_000)


def _event_loop_lag() -> dict[str, float]:
    """Emit a burst into a stalled sink while timing an event-loop ticker.

    If a diagnostic call blocked the loop, the tick overshoot would spike with
    the burst rather than stay near the scheduler's ordinary jitter.

    Returns
    -------
    dict of str to float
        Worst and median tick overshoot in microseconds, plus the burst seconds.
    """
    stall = threading.Event()

    async def run() -> tuple[float, list[float]]:
        root, blocking = _stalled_worker(stall)
        collector = diagnostics.get_logger("ishiban.collector")
        stop = asyncio.Event()
        overshoots: list[float] = []
        ticker_task = asyncio.create_task(_ticker(stop, overshoots))
        with _silenced_stderr():
            try:
                started = time.perf_counter()
                for _ in range(STALL_EMITS):
                    collector.warning(_MESSAGES[0])
                    await asyncio.sleep(0)
                burst = time.perf_counter() - started
            finally:
                root.remove_handler(blocking)
                stall.set()
        stop.set()
        await ticker_task
        root.flush_handlers()
        return burst, overshoots

    burst, overshoots = asyncio.run(run())
    micros = overshoots or [0.0]
    return {
        "burst_seconds": round(burst, 4),
        "worst_tick_overshoot_us": round(max(micros), 3),
        "median_tick_overshoot_us": round(statistics.median(micros), 3),
    }


def main() -> None:
    """Run every measurement and print the result object."""
    stdlib_rounds = []
    femto_rounds = []
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as sink:
        for round_index in range(REPETITIONS):
            # Alternate the order so environmental drift affects both paths.
            if round_index % 2 == 0:
                stdlib_rounds.append(_summarize(_time_stdlib(sink)))
                femto_rounds.append(_summarize(_time_femtologging()))
            else:
                femto_rounds.append(_summarize(_time_femtologging()))
                stdlib_rounds.append(_summarize(_time_stdlib(sink)))
    results = {
        "burst_emits": BURST_EMITS,
        "repetitions": REPETITIONS,
        "stdlib_per_call": _merge(stdlib_rounds),
        "femtologging_per_call": _merge(femto_rounds),
        "stalled_sink": _stalled_caller(),
        "event_loop_under_stalled_sink": _event_loop_lag(),
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
