"""Selection tests for bounded stale-active reconciliation candidates."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.runtime_evidence import STALE_ACTIVE_STATES, is_stale_active_projection
from ishiban.stale_active_reconciler import (
    MAX_STALE_ACTIVE_RECONCILES,
    select_stale_active_candidates,
)


def _projection(**overrides: object) -> dict[str, object]:
    """Build one stale-running projection dict with targeted overrides.

    Returns
    -------
    dict[str, object]
        Session projection payload suitable for ``is_stale_active_projection``.
    """
    row: dict[str, object] = {
        "state": "running",
        "removed": False,
        "lastEvidenceGeneration": 1,
        "lastActivityEventId": 10,
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize(
    ("projection", "expected"),
    [
        (None, False),
        (_projection(), True),
        (_projection(lastEvidenceGeneration=2), False),
        (_projection(state="idle"), False),
        (_projection(removed=True), False),
        (_projection(lastActivityEventId=11), False),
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
    projection: dict[str, object] | None, *, expected: bool
) -> None:
    """Only non-removed active states from older generations match the guard."""
    assert (
        is_stale_active_projection(
            projection, generation=2, expected_activity_event_id=10
        )
        is expected
    ), "Stale-active guard must enforce state, generation, and watermark."


@given(
    rows=st.lists(
        st.tuples(
            st.sampled_from(["running", "pending", "waiting", "idle", "unknown"]),
            st.sampled_from(["idle", "running", None]),
            st.integers(min_value=1, max_value=2),
            st.booleans(),
            st.integers(min_value=0, max_value=1_000_000),
        ),
        min_size=0,
        max_size=MAX_STALE_ACTIVE_RECONCILES + 15,
    )
)
def test_select_stale_active_candidates_bounds_and_prioritizes_unarchived(
    rows: list[tuple[str, str | None, int, bool, int]],
) -> None:
    """Selection enforces bound, idle-catalogue check, and unarchived-first order."""
    by_id = {f"s-{idx:03d}": row for idx, row in enumerate(rows)}
    projections = [
        {
            "sessionId": sid,
            "state": row[0],
            "removed": False,
            "lastEvidenceGeneration": row[2],
            "lastActivityEventId": idx + 1,
        }
        for idx, (sid, row) in enumerate(by_id.items())
    ]
    catalogue = [
        RawSession(
            id=sid,
            is_archived=row[3],
            last_message_at=row[4],
            status=RawSessionStatus(type=row[1]) if row[1] is not None else None,
        )
        for sid, row in by_id.items()
    ]
    selected = select_stale_active_candidates(projections, catalogue, generation=2)
    assert len(selected) <= MAX_STALE_ACTIVE_RECONCILES, (
        "Candidate list must respect the per-sweep bound."
    )
    for item in selected:
        row = by_id[item.session_id]
        assert row[0] in STALE_ACTIVE_STATES, "Only stale active states qualify."
        assert row[1] == "idle", "Catalogue must contradict stale state with idle."
        assert row[2] != 2, "Current-generation evidence must not be selected."
    archived_flags = [item.is_archived for item in selected]
    assert archived_flags == sorted(archived_flags), (
        "Unarchived sessions must precede archived sessions."
    )
