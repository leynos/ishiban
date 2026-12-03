"""Exported evidence reads as stale whenever the collector stopped reporting."""

import datetime as dt

import pytest
from hypothesis import given
from hypothesis import strategies as st
from status_feed_support import EXPORTED_AT

from ishiban.status_feed.evidence import (
    ATTACHED_STATES,
    DEFAULT_STALE_AFTER_SECONDS,
    assess_evidence,
)
from ishiban.status_feed.model import FeedCollector

COLLECTOR_STATES = (
    "stopped",
    "connecting",
    "catalogue_ready",
    "following",
    "disconnected",
    "error",
)


def _collector(state: str = "following", error: str | None = None) -> FeedCollector:
    """Build collector health with one earlier Lody observation.

    Returns
    -------
    FeedCollector
        Health in the requested state.
    """
    return FeedCollector(
        state=state,
        generation=2,
        last_error=error,
        last_received_at="2026-12-03T08:00:00.000+00:00",
    )


def _written(seconds_before_export: float) -> str:
    """Format a journal write relative to the fixed export instant.

    Returns
    -------
    str
        The ISO-8601 timestamp of that write.
    """
    written = EXPORTED_AT - dt.timedelta(seconds=seconds_before_export)
    return written.isoformat(timespec="milliseconds")


@pytest.mark.parametrize(
    ("collector", "written_at", "expected"),
    [
        (_collector(), _written(60), "current"),
        (_collector(), _written(DEFAULT_STALE_AFTER_SECONDS), "current"),
        (_collector(), _written(DEFAULT_STALE_AFTER_SECONDS + 1), "stale"),
        (_collector("catalogue_ready"), _written(60), "current"),
        (_collector("stopped"), _written(60), "stale"),
        (_collector("disconnected", "observer exited"), _written(1), "stale"),
        (_collector("connecting"), _written(1), "stale"),
        (_collector(error="Catalogue refresh unavailable."), _written(60), "degraded"),
        (_collector(), None, "unavailable"),
        (_collector(), "not a timestamp", "unavailable"),
        (_collector(), "2026-12-03T09:59:00", "unavailable"),
        # A journal clock slightly ahead of the exporter is not evidence loss.
        (_collector(), _written(-5), "current"),
    ],
)
def test_evidence_status(
    collector: FeedCollector, written_at: str | None, expected: str
) -> None:
    """Each collector condition maps to one documented evidence status."""
    evidence = assess_evidence(collector, written_at, EXPORTED_AT)
    assert evidence.status == expected, evidence.reason
    assert evidence.reason, "Every status must explain itself."
    assert evidence.last_observation_at == collector.last_received_at, (
        "The last Lody observation is reported independently of the status."
    )
    assert evidence.last_journal_write_at == written_at, (
        "The supporting journal timestamp is published unchanged."
    )


def test_degraded_reason_repeats_the_collector_warning() -> None:
    """A source-health warning is surfaced rather than hidden by liveness."""
    warning = "Catalogue refresh unavailable; associations may be stale."
    evidence = assess_evidence(_collector(error=warning), _written(30), EXPORTED_AT)
    assert evidence.reason == warning, "The reader must see the recorded warning."


@given(
    state=st.sampled_from(COLLECTOR_STATES),
    error=st.none() | st.text(max_size=20),
    age=st.integers(min_value=-3600, max_value=10**7),
    stale_after=st.integers(min_value=1, max_value=10**6),
)
def test_current_evidence_requires_attached_recent_clean_collector(
    state: str, error: str | None, age: int, stale_after: int
) -> None:
    """No export time can make detached, old or warned evidence read current."""
    evidence = assess_evidence(
        _collector(state, error), _written(age), EXPORTED_AT, stale_after
    )
    is_current = evidence.status == "current"
    expected = state in ATTACHED_STATES and age <= stale_after and error is None
    assert is_current == expected, "Current evidence has exactly three conditions."
    if state not in ATTACHED_STATES or age > stale_after:
        assert evidence.status == "stale", "Lost collection must read as stale."
