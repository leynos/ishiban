"""Emit bounded, identity-free diagnostics for read-only background probes.

``ishiban.background_schedule`` and ``ishiban.background_tasks`` use the
fixed source and failure labels. ``ishiban.native_status_reader`` classifies
failures with the same categories from ``ishiban.read_failure`` but does not
log; ``ishiban.native_sweep_batch`` aggregates those outcomes and emits one
warning per category for each sweep.
"""

import typing as typ

from ishiban.read_failure import read_failure_category

if typ.TYPE_CHECKING:
    import logging


def warn_probe_failure(logger: logging.Logger, source: str, error: Exception) -> None:
    """Log one expected failure using only fixed source and category labels."""
    logger.warning(
        "Background probe unavailable source=%s category=%s",
        source,
        read_failure_category(error),
    )
