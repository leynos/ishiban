"""Emit bounded, identity-free diagnostics for read-only background probes.

``ishiban.background_schedule`` and ``ishiban.background_tasks`` use the
fixed source and failure labels. ``ishiban.native_status_reader`` classifies
failures with the same categories from ``ishiban.read_failure`` but does not
log; ``ishiban.native_sweep_batch`` aggregates those outcomes and emits one
warning per category for each sweep.
"""

from __future__ import annotations

import typing as typ

from ishiban.read_failure import read_failure_category

if typ.TYPE_CHECKING:
    from ishiban.diagnostics import LoggerSink


def warn_probe_failure(logger: LoggerSink, source: str, error: Exception) -> None:
    """Log one expected failure using only fixed source and category labels."""
    logger.warning(
        f"Background probe unavailable source={source} "
        f"category={read_failure_category(error)}"
    )
