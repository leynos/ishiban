"""Measure representative CLI workloads through Cuprum.

Run with ``.venv/bin/python tools/benchmark_cli_processes.py`` from the
repository root. The script prints one JSON object so a reviewer can copy the raw
figures into the adoption postmortem at
``docs/postmortems/cuprum-v0-2-0-beta3-adoption.md``.

The workloads mirror the production reads: a bounded JSON object read, a 32 MiB
catalogue-shaped read, the long-lived observer line stream, and cancellation of a
TERM-resistant child. Each measurement is repeated so a single scheduling hiccup
cannot be mistaken for a difference.
"""

import asyncio
import contextlib
import json
import os
import pathlib
import resource
import statistics
import sys
import tempfile
import time
import typing as typ

from ishiban.lody import ReadLimits, observer_lines, read_json_object
from ishiban.protocol import MAX_LINE_BYTES

if typ.TYPE_CHECKING:
    import collections.abc as cabc

CATALOGUE_BYTES = 32 * 1024 * 1024
REPETITIONS = 5
OBSERVER_LINES = 1000


def _fake_lody(directory: pathlib.Path, name: str, body: str) -> pathlib.Path:
    """Write one fake ``lody`` executable named ``name`` that runs ``body``.

    Returns
    -------
    pathlib.Path
        The executable path.
    """
    executable = directory / name
    executable.write_text(
        f"#!{sys.executable}\nimport json, sys, time\n{body}\n", encoding="utf-8"
    )
    executable.chmod(0o700)
    return executable


def _catalogue_body() -> str:
    """Return Python source that writes a 32 MiB catalogue object.

    Returns
    -------
    str
        A statement that writes one large JSON object to stdout.
    """
    # Leave room for the JSON wrapper so the whole response stays under the cap.
    padding = CATALOGUE_BYTES - 128
    return (
        "sys.stdout.write(json.dumps({'ok': True, 'workspaceId': 'w', "
        f"'sessions': [], 'pad': 'x' * {padding}}}))\n"
        "sys.stdout.flush()\n"
    )


async def _time_repeated(
    operation: cabc.Callable[[], cabc.Awaitable[None]], repetitions: int
) -> list[float]:
    """Run one asynchronous operation and time each repetition.

    Returns
    -------
    list of float
        One elapsed time in seconds per repetition.
    """
    timings = []
    for _ in range(repetitions):
        started = time.perf_counter()
        await operation()
        timings.append(time.perf_counter() - started)
    return timings


async def _time_json_object(executable: str, repetitions: int) -> list[float]:
    """Time one bounded JSON object read with a lingering child.

    Returns
    -------
    list of float
        One elapsed time in seconds per repetition.
    """

    async def read() -> None:
        """Read one small object with the default cap and deadline."""
        await read_json_object(
            ("session", "list", "--json"),
            executable=executable,
            limits=ReadLimits(1_048_576, 20.0),
        )

    return await _time_repeated(read, repetitions)


async def _time_large_catalogue(executable: str, repetitions: int) -> list[float]:
    """Time a thirty-two megabyte catalogue read.

    Returns
    -------
    list of float
        One elapsed time in seconds per repetition.
    """

    async def read() -> None:
        """Read the large catalogue and reject a short fixture.

        Raises
        ------
        RuntimeError
            If the fixture produced a short read.
        """
        data = await read_json_object(
            ("session", "list", "--json"),
            executable=executable,
            limits=ReadLimits(CATALOGUE_BYTES, 60.0),
        )
        if len(data) < CATALOGUE_BYTES // 2:
            message = "the catalogue fixture was too small"
            raise RuntimeError(message)

    return await _time_repeated(read, repetitions)


async def _time_observer_lines(executable: str, repetitions: int) -> list[float]:
    """Time reading one thousand observer lines to end of stream.

    Returns
    -------
    list of float
        One elapsed time in seconds per repetition.

    Raises
    ------
    RuntimeError
        If the fixture produced the wrong number of records.
    """
    timings = []
    for _ in range(repetitions):
        started = time.perf_counter()
        seen = 0
        async with observer_lines(
            "leynos", executable=executable, max_line_bytes=MAX_LINE_BYTES
        ) as lines:
            async for _line in lines:
                seen += 1
        timings.append(time.perf_counter() - started)
        if seen != OBSERVER_LINES:
            message = f"expected {OBSERVER_LINES} lines, saw {seen}"
            raise RuntimeError(message)
    return timings


async def _time_cancel_term_resistant(executable: str, repetitions: int) -> list[float]:
    """Time cancelling a child that ignores SIGTERM.

    Returns
    -------
    list of float
        One elapsed time in seconds per repetition, from start to teardown.
    """
    timings = []
    for _ in range(repetitions):
        started = time.perf_counter()
        ready = asyncio.Event()
        task = asyncio.create_task(
            _consume_until_ready(executable, ready),
        )
        # Wait for readiness rather than a fixed delay: if startup is slow, a
        # fixed sleep could cancel before SIG_IGN is installed and measure an
        # ordinary teardown instead of the TERM-resistant one.
        async with asyncio.timeout(10):
            await ready.wait()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        timings.append(time.perf_counter() - started)
    return timings


async def _consume_until_ready(executable: str, ready: asyncio.Event) -> None:
    """Read the observer, signalling readiness after its first line.

    The fixture installs its SIGTERM handler before it writes its first line, so
    one line proves the handler is in place before the caller cancels.

    Parameters
    ----------
    executable : str
        The fake ``lody`` executable to read.
    ready : asyncio.Event
        Set once the first record arrives.
    """
    async with observer_lines(
        "leynos", executable=executable, max_line_bytes=MAX_LINE_BYTES
    ) as lines:
        async for _line in lines:
            ready.set()


def _summary(timings: list[float]) -> dict[str, float]:
    """Summarize one timing series.

    Returns
    -------
    dict of str to float
        Median, minimum, maximum and repetition count in seconds.
    """
    return {
        "median_s": round(statistics.median(timings), 4),
        "min_s": round(min(timings), 4),
        "max_s": round(max(timings), 4),
        "repetitions": len(timings),
    }


def _peak_rss_kib() -> int:
    """Return the process's peak resident set size in KiB.

    ``getrusage().ru_maxrss`` is in kilobytes on Linux but in bytes on macOS,
    where dividing by 1024 keeps the reported figure comparable across hosts.

    Returns
    -------
    int
        Peak resident memory in KiB.
    """
    peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak // 1024 if sys.platform == "darwin" else peak


async def main() -> None:
    """Run every workload and print the result object."""
    with tempfile.TemporaryDirectory() as workdir:
        directory = pathlib.Path(workdir)
        small = _fake_lody(
            directory,
            "lody-small",
            "sys.stdout.write(json.dumps({'ok': True, 'workspaceId': 'w', "
            "'sessions': []}))\nsys.stdout.flush()\ntime.sleep(30)",
        )
        large = _fake_lody(directory, "lody-large", _catalogue_body())
        lines = _fake_lody(
            directory,
            "lody-lines",
            f"for index in range({OBSERVER_LINES}):\n"
            "    sys.stdout.write(json.dumps({'sequence': index}) + '\\n')\n"
            "sys.stdout.flush()",
        )
        stubborn = _fake_lody(
            directory,
            "lody-stubborn",
            "import signal\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "for index in range(1_000_000):\n"
            "    sys.stdout.write(json.dumps({'sequence': index}) + '\\n')\n"
            "    sys.stdout.flush()\n"
            "    time.sleep(0.01)",
        )
        results: dict[str, dict[str, typ.Any]] = {
            "bounded_json_object": _summary(
                await _time_json_object(str(small), REPETITIONS)
            ),
            "large_catalogue_32mib": _summary(
                await _time_large_catalogue(str(large), REPETITIONS)
            ),
            "observer_1000_lines": _summary(
                await _time_observer_lines(str(lines), REPETITIONS)
            ),
            "cancel_term_resistant": _summary(
                await _time_cancel_term_resistant(str(stubborn), REPETITIONS)
            ),
            "peak_rss_kib": {"value": _peak_rss_kib()},
        }
    print(json.dumps({"implementation": "cuprum", "results": results}, indent=2))


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    asyncio.run(main())
