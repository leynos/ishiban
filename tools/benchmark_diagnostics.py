"""Compare the stdlib and Femtologging diagnostic paths for the collector.

Run from the repository root with the project venv::

    .venv/bin/python -m tools.benchmark_diagnostics

The tool measures the things the adoption claims. First, the cost of one
diagnostic call on the calling thread, since that is what the collector pays
while it also reads Lody and writes SQLite. Second, whether a slow sink stalls
the caller or the event loop, which is the "logging does not stall collection"
claim stated directly. Third, the cost when the call is suppressed by level and
the CPU and memory a burst spends, so the cheaper emitting path is not reported
without its counterweight.

Both paths emit the same allowlisted collector messages. The stdlib path uses a
``logging.Logger`` with a stream handler that formats and writes on the calling
thread, which is the true baseline. The Femtologging path uses
``ishiban.diagnostics``; its caller only enqueues, so a counting Python handler
captures delivery off the calling thread without overflowing the production
stderr queue.

Results are printed as one JSON object so a reviewer can copy the raw figures
into ``docs/postmortems/femtologging-v0-2-0-beta1-adoption.md``. The harness
itself lives in ``tools/diagnostics_benchmark_support.py``.
"""

import json
import os
import tempfile

from tools.diagnostics_benchmark_paths import (
    event_loop_lag,
    femtologging_burst,
    realistic_traffic,
    resource_delta,
    stalled_caller,
    stdlib_burst,
    time_femtologging,
    time_femtologging_disabled,
    time_stdlib,
    time_stdlib_disabled,
)
from tools.diagnostics_benchmark_support import BURST_EMITS, merge, summarize

REPETITIONS = 5


def main() -> None:
    """Run every measurement and print the result object."""
    stdlib_rounds = []
    femto_rounds = []
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as sink:
        for round_index in range(REPETITIONS):
            # Alternate the order so environmental drift affects both paths.
            if round_index % 2 == 0:
                stdlib_rounds.append(summarize(time_stdlib(sink)))
                femto_rounds.append(summarize(time_femtologging()))
            else:
                femto_rounds.append(summarize(time_femtologging()))
                stdlib_rounds.append(summarize(time_stdlib(sink)))
    results = {
        "burst_emits": BURST_EMITS,
        "repetitions": REPETITIONS,
        "stdlib_per_call": merge(stdlib_rounds),
        "femtologging_per_call": merge(femto_rounds),
        "stdlib_disabled_per_call": summarize(time_stdlib_disabled()),
        "femtologging_disabled_per_call": summarize(time_femtologging_disabled()),
        "realistic_reconnect_traffic": realistic_traffic(),
        "stalled_sink": stalled_caller(),
        "event_loop_under_stalled_sink": event_loop_lag(),
        "cpu_and_rss": {
            "stdlib_burst": resource_delta(stdlib_burst),
            "femtologging_burst": resource_delta(femtologging_burst),
        },
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
