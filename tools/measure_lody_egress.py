"""Measure the bytes that Lody commands move while one workload runs.

Run with ``.venv/bin/python tools/measure_lody_egress.py --label history --
lody session history SESSION --json`` from the repository root. The script
prints one JSON object of totals by operation and destination class.

Every ``lody`` child of the workload loads ``lody-socket-probe.mjs``. Clients
outside the workload, such as the Lody daemon, are never counted. See
``docs/lody-egress.md`` for the procedure, the baseline and the limits.
"""

import argparse
import contextlib
import dataclasses as dc
import json
import os
import pathlib
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - own a process group to stop a workload whole.
import sys
import tempfile
import time
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

PROBE = pathlib.Path(__file__).with_name("lody-socket-probe.mjs")
PROGRAMS = ("ishiban", "lody")
STOP_SECONDS = 10
FIELDS = ("connections", "received", "sent")

type Totals = dict[str, dict[str, int]]


@dc.dataclass(frozen=True, slots=True)
class Workload:
    """One labelled command and the longest time to observe it."""

    label: str
    seconds: float
    command: tuple[str, ...]


def _environment(reports: pathlib.Path) -> dict[str, str]:
    """Load the probe into every Node process that the workload starts.

    Returns
    -------
    dict
        The caller's environment with the probe added.
    """
    options = f"{os.environ.get('NODE_OPTIONS', '')} --import {PROBE.as_uri()}"
    return {
        **os.environ,
        "NODE_OPTIONS": options.strip(),
        "ISHIBAN_EGRESS_DIR": str(reports),
    }


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Interrupt the whole process group, then kill whatever remains."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGINT)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(STOP_SECONDS)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    # A child in uninterruptible sleep outlives SIGKILL. Report without it.
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(STOP_SECONDS)


@contextlib.contextmanager
def _started(
    workload: Workload, reports: pathlib.Path
) -> cabc.Iterator[subprocess.Popen[bytes]]:
    """Own the workload's process group and discard all of its output.

    Yields
    ------
    subprocess.Popen
        The running workload, which stops when the block ends.
    """
    process = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - _workload accepts two programs only.
        workload.command,
        env=_environment(reports),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        _stop(process)


def _run(workload: Workload, reports: pathlib.Path) -> tuple[bool, float]:
    """Run the workload until it ends or its time is up.

    Returns
    -------
    tuple
        Whether it ended by itself, and the seconds observed.
    """
    began = time.monotonic()
    is_finished = False
    with (
        _started(workload, reports) as process,
        contextlib.suppress(subprocess.TimeoutExpired),
    ):
        process.wait(workload.seconds)
        is_finished = True
    # The probe counts until the workload has stopped, so time that as well.
    return is_finished, time.monotonic() - began


def collect(reports: pathlib.Path) -> dict[str, dict[str, object]]:
    """Add up the probe reports by operation and destination class.

    Returns
    -------
    dict
        For example, ``{"session.list": {"processes": 1, "traffic": {...}}}``.
    """
    operations: dict[str, tuple[int, Totals]] = {}
    for path in sorted(reports.glob("*.json")):
        report = json.loads(path.read_bytes())
        count, traffic = operations.get(report["operation"], (0, {}))
        for kind, totals in report["totals"].items():
            known = traffic.setdefault(kind, dict.fromkeys(FIELDS, 0))
            for field in FIELDS:
                known[field] += totals[field]
        operations[report["operation"]] = (count + 1, traffic)
    return {
        name: {"processes": count, "traffic": traffic}
        for name, (count, traffic) in sorted(operations.items())
    }


def measure(workload: Workload) -> dict[str, object]:
    """Run one workload and describe its traffic.

    Returns
    -------
    dict
        Totals only. The command itself is not repeated, because its
        arguments can name a session.
    """
    with tempfile.TemporaryDirectory(prefix="ishiban-egress-") as directory:
        reports = pathlib.Path(directory)
        is_finished, elapsed = _run(workload, reports)
        return {
            "label": workload.label,
            "seconds": round(elapsed, 1),
            "endedByItself": is_finished,
            "unit": "TCP payload bytes, including TLS",
            "operations": collect(reports),
        }


def _workload(arguments: list[str]) -> Workload:
    """Accept only the two programs whose traffic this script can explain.

    Returns
    -------
    Workload
        The validated request.
    """
    parser = argparse.ArgumentParser(description="Measure Lody traffic.")
    parser.add_argument("--label", required=True, help="a name for this run")
    parser.add_argument("--seconds", type=float, default=60, help="longest run")
    parser.add_argument("command", nargs="+", help="an ishiban or lody command")
    options = parser.parse_args(arguments)
    if pathlib.Path(options.command[0]).name not in PROGRAMS:
        parser.error("the command must be ishiban or lody")
    return Workload(options.label, options.seconds, tuple(options.command))


if __name__ == "__main__":
    json.dump(measure(_workload(sys.argv[1:])), sys.stdout, indent=2)
    sys.stdout.write("\n")
