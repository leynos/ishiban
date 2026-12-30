"""Stale-active evidence guard and idle catalogue membership tests."""

import dataclasses as dc

import pytest

from ishiban import runtime_evidence
from ishiban.live_background_probe import idle_session_ids
from ishiban.observation import DiscoveredSession, SessionStatus


def _projection(**overrides: object) -> runtime_evidence.ProjectionEvidence:
    """Build one stale-running evidence value with targeted overrides.

    Returns
    -------
    runtime_evidence.ProjectionEvidence
        Typed runtime facts suitable for stale-active policy.
    """
    return dc.replace(
        runtime_evidence.ProjectionEvidence(
            removed=False,
            state="running",
            evidence_generation=1,
            activity_watermark=10,
        ),
        **overrides,
    )


@pytest.mark.parametrize(
    ("projection", "expected"),
    [
        (None, False),
        (_projection(), True),
        (_projection(evidence_generation=2), False),
        (_projection(state="idle"), False),
        (_projection(removed=True), False),
        (_projection(activity_watermark=11), False),
    ],
    ids=[
        "missing-projection",
        "stale-running-matching-watermark",
        "fresh-current-generation",
        "already-idle",
        "removed-tombstone",
        "watermark-moved-on",
    ],
)
def test_is_stale_active_projection_enforces_generation_and_watermark(
    projection: runtime_evidence.ProjectionEvidence | None, *, expected: bool
) -> None:
    """Only non-removed active states from older generations match the guard."""
    assert (
        runtime_evidence.is_stale_active_projection(
            projection, generation=2, expected_activity_event_id=10
        )
        is expected
    ), "Stale-active guard must enforce state, generation, and watermark."


@pytest.mark.parametrize(
    "last_message_at",
    [float("nan"), float("inf"), -float("inf"), None],
    ids=["nan", "inf", "neg-inf", "null"],
)
def test_adapter_idle_session_ids_ignore_recency(
    last_message_at: float | None,
) -> None:
    """Only rows reported idle become members, whatever their recency."""
    idle_ids = idle_session_ids([
        DiscoveredSession(id="s3", last_message_at=None, status=None),
        DiscoveredSession(
            id="s1",
            last_message_at=last_message_at,
            status=SessionStatus(type="idle"),
        ),
        DiscoveredSession(
            id="s2",
            last_message_at=1_796_840_000_000,
            status=SessionStatus(type="running"),
        ),
    ])
    assert idle_ids == frozenset({"s1"}), "Only idle wire rows become members."
