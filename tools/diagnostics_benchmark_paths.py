"""Path measurements for the diagnostic benchmark.

Each function here measures one claim: the emitting cost, the suppressed cost,
caller CPU and memory, a realistic reconnect cycle, or the behaviour of the
caller and the event loop against a sink that never drains. The primitives they
share live in ``tools/diagnostics_benchmark_support.py``; the entry point that
runs them all is ``tools/benchmark_diagnostics.py``.
"""

import asyncio
import logging
import resource
import statistics
import threading
import time
import typing as typ
from pathlib import Path

from ishiban import diagnostics
from tools.diagnostics_benchmark_support import (
    BURST_EMITS,
    MESSAGES,
    RECONNECT_CYCLES,
    RECONNECT_WARNINGS,
    STALL_EMITS,
    TICK_SECONDS,
    BlockingHandler,
    CountHandler,
    Discard,
    TextSink,
    emit_series,
    measure_burst,
    silenced_stderr,
    stdlib_logger,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import femtologging


def time_stdlib(
    sink: TextSink,
    *,
    name: str = "benchmark.stdlib",
    level: int = logging.WARNING,
) -> list[float]:
    """Time one burst of warnings through a standard-library logger.

    The handler formats and writes on the calling thread, which is the cost
    Femtologging moves off it, so this is the honest baseline. Passing a level
    above the emitted call measures the disabled path instead, where only the
    level check runs.

    Parameters
    ----------
    sink
        Text stream the handler writes to.
    name
        The logger name, so each measurement gets its own registry entry.
    level
        Threshold the logger admits; ``logging.ERROR`` suppresses the burst.

    Returns
    -------
    list of float
        One elapsed time per message, in seconds.
    """
    with stdlib_logger(name, sink, level=level) as logger:
        return measure_burst(logger.warning, BURST_EMITS)


def time_femtologging() -> list[float]:
    """Time one burst of warnings through the Ishiban boundary.

    The measured cost is what the caller pays: Femtologging enqueues the record
    and returns, and the shared worker calls the handler off the calling thread.

    Returns
    -------
    list of float
        One elapsed time per message, in seconds.
    """
    counter = CountHandler()
    root = diagnostics.get_logger("root")
    root.add_handler(counter)
    collector = diagnostics.get_logger("ishiban.collector")
    collector.set_level("WARNING")
    try:
        return measure_burst(collector.warning, BURST_EMITS)
    finally:
        root.flush_handlers()
        root.remove_handler(counter)


def time_stdlib_disabled() -> list[float]:
    """Time warnings the stdlib logger's level rejects.

    A level check is all the caller pays when diagnostics are off; measuring it
    keeps the "logging disabled" case separate from the emitting case.

    Returns
    -------
    list of float
        One elapsed time per suppressed call, in seconds.
    """
    return time_stdlib(Discard(), name="benchmark.stdlib.disabled", level=logging.ERROR)


def time_femtologging_disabled() -> list[float]:
    """Time warnings the Femtologging logger's level rejects.

    Returns
    -------
    list of float
        One elapsed time per suppressed call, in seconds.
    """
    collector = diagnostics.get_logger("ishiban.collector")
    collector.set_level("ERROR")
    try:
        return measure_burst(collector.warning, BURST_EMITS)
    finally:
        collector.set_level("WARNING")


def resource_delta(burst: cabc.Callable[[], None]) -> dict[str, float]:
    """Measure CPU time and resident memory around ``burst``.

    The collector is a long-lived process, so both the CPU it spends and the
    memory it retains across a burst are part of the cost a caller cares about.

    Parameters
    ----------
    burst
        Callable that emits the whole measured workload.

    Returns
    -------
    dict of str to float
        CPU seconds and resident-set growth in kilobytes.
    """
    before_cpu = resource.getrusage(resource.RUSAGE_SELF)
    before_rss = resident_kb()
    burst()
    after_cpu = resource.getrusage(resource.RUSAGE_SELF)
    return {
        "cpu_seconds": round(
            (after_cpu.ru_utime - before_cpu.ru_utime)
            + (after_cpu.ru_stime - before_cpu.ru_stime),
            4,
        ),
        "rss_growth_kb": float(max(0, resident_kb() - before_rss)),
    }


def resident_kb() -> int:
    """Return this process's resident set size in kilobytes.

    Returns
    -------
    int
        ``VmRSS`` from ``/proc/self/status``, or zero where it is unavailable.
    """
    try:
        with Path("/proc/self/status").open(encoding="utf-8") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        return 0
    return 0


def realistic_traffic() -> dict[str, float]:
    """Time a reconnect cycle's worth of diagnostics through both paths.

    A collector reconnect emits a handful of bounded warnings, not a burst, so
    the honest comparison is total seconds for a realistic cycle rather than
    per-call microseconds.

    Returns
    -------
    dict of str to float
        Total seconds for the stdlib and Femtologging cycles.
    """
    total = RECONNECT_CYCLES * RECONNECT_WARNINGS
    with stdlib_logger("benchmark.stdlib.reconnect", Discard()) as logger:
        started = time.perf_counter()
        emit_series(logger.warning, total)
        stdlib_seconds = time.perf_counter() - started

    collector = diagnostics.get_logger("ishiban.collector")
    collector.set_level("WARNING")
    started = time.perf_counter()
    emit_series(collector.warning, total)
    femto_seconds = time.perf_counter() - started
    diagnostics.get_logger("root").flush_handlers()
    return {
        "cycles": float(RECONNECT_CYCLES),
        "warnings_per_cycle": float(RECONNECT_WARNINGS),
        "stdlib_seconds": round(stdlib_seconds, 4),
        "femtologging_seconds": round(femto_seconds, 4),
    }


def stalled_worker(
    stall: threading.Event,
) -> tuple[femtologging.FemtoLogger, BlockingHandler]:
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
    blocking = BlockingHandler(stall)
    root.add_handler(blocking)
    diagnostics.get_logger("ishiban.collector").set_level("WARNING")
    return root, blocking


def stalled_caller() -> dict[str, float]:
    """Measure a burst against a sink that never drains.

    Returns
    -------
    dict of str to float
        Seconds for the burst and shutdown, and the dropped-record count.
    """
    stall = threading.Event()
    root, blocking = stalled_worker(stall)
    collector = diagnostics.get_logger("ishiban.collector")
    before = root.get_dropped()
    with silenced_stderr():
        try:
            started = time.perf_counter()
            for _ in range(STALL_EMITS):
                collector.warning(MESSAGES[0])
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


async def ticker(stop: asyncio.Event, overshoots: list[float]) -> None:
    """Record how far each 1 ms wake-up overshoots while ``stop`` is clear."""
    while not stop.is_set():
        started = time.perf_counter()
        await asyncio.sleep(TICK_SECONDS)
        overshoots.append((time.perf_counter() - started - TICK_SECONDS) * 1_000_000)


class EventLoopRun(typ.NamedTuple):
    """The burst seconds and tick overshoots one looped measurement produced."""

    burst_seconds: float
    overshoots: list[float]


def event_loop_lag() -> dict[str, float]:
    """Emit a burst into a stalled sink while timing an event-loop ticker.

    If a diagnostic call blocked the loop, the tick overshoot would spike with
    the burst rather than stay near the scheduler's ordinary jitter.

    Returns
    -------
    dict of str to float
        Worst and median tick overshoot in microseconds, plus the burst seconds.
    """
    stall = threading.Event()

    async def run() -> EventLoopRun:
        """Measure the burst and the tick overshoots it causes.

        Returns
        -------
        EventLoopRun
            The burst duration and the observed tick overshoots.
        """
        root, blocking = stalled_worker(stall)
        collector = diagnostics.get_logger("ishiban.collector")
        stop = asyncio.Event()
        overshoots: list[float] = []
        ticker_task = asyncio.create_task(ticker(stop, overshoots))
        with silenced_stderr():
            try:
                started = time.perf_counter()
                for _ in range(STALL_EMITS):
                    collector.warning(MESSAGES[0])
                    await asyncio.sleep(0)
                burst = time.perf_counter() - started
            finally:
                root.remove_handler(blocking)
                stall.set()
        stop.set()
        await ticker_task
        root.flush_handlers()
        return EventLoopRun(burst, overshoots)

    result = asyncio.run(run())
    micros = result.overshoots or [0.0]
    return {
        "burst_seconds": round(result.burst_seconds, 4),
        "worst_tick_overshoot_us": round(max(micros), 3),
        "median_tick_overshoot_us": round(statistics.median(micros), 3),
    }


def femtologging_burst() -> None:
    """Emit one burst through the boundary, for resource measurement."""
    measure_burst(diagnostics.get_logger("ishiban.collector").warning, BURST_EMITS)


def stdlib_burst() -> None:
    """Emit one burst through a discarded stdlib handler, for resources.

    The handler discards text, so this measures formatting and dispatch rather
    than a slow device, matching the Femtologging burst's counting handler.
    """
    with stdlib_logger("benchmark.stdlib.resources", Discard()) as logger:
        measure_burst(logger.warning, BURST_EMITS)
