"""Check exact read-counter changes without resetting other callers' totals."""

import contextlib
import typing as typ
from collections import Counter

import pytest

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@contextlib.contextmanager
def counted_reads(*labels: str) -> cabc.Iterator[None]:
    """Require one increment for each expected occurrence.

    Yields
    ------
    None
        For example, a timeout increments both unavailable and deadline.
    """
    before = diagnostics.read_outcome_counts()
    try:
        yield
    finally:
        changes = Counter(diagnostics.read_outcome_counts())
    changes.subtract(before)
    if changes != Counter(labels):
        pytest.fail(f"Expected {labels}, observed {+changes}")
