"""Emit bounded, identity-free diagnostics for read-only background probes."""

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
