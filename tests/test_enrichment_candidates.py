"""Verify pure candidate selection for collector activity and family recency."""

import operator

import hypothesis as hyp
from hypothesis import strategies as st

from ishiban.enrichment_candidates import (
    resolve_multi_session_families,
    select_recency_candidates,
    select_unknown_activity_candidates,
)
from ishiban.protocol import RawSession


def test_unknown_candidates_prioritize_unarchived_and_recent() -> None:
    """Unarchived recent unknown sessions sort ahead of archived ones."""
    projections: list[dict[str, object]] = [
        {"sessionId": "arch", "state": "unknown", "removed": False, "archived": True},
        {"sessionId": "known", "state": "idle", "removed": False, "archived": False},
        {"sessionId": "gone", "state": "unknown", "removed": True, "archived": False},
        {"sessionId": "older", "state": "unknown", "removed": False, "archived": False},
        {"sessionId": "newer", "state": "unknown", "removed": False, "archived": False},
    ]
    catalogue = [
        RawSession(id="arch", is_archived=True, last_message_at=9_000),
        RawSession(id="known", is_archived=False, last_message_at=8_000),
        RawSession(id="gone", is_archived=False, last_message_at=7_000),
        RawSession(id="older", is_archived=False, last_message_at=1_000),
        RawSession(id="newer", is_archived=False, last_message_at=5_000),
    ]
    selected = select_unknown_activity_candidates(projections, catalogue)
    assert [item.session_id for item in selected] == ["newer", "older", "arch"], (
        "Unknown candidates must skip known or removed rows and prefer "
        "unarchived recent sessions."
    )


def test_recency_candidates_skip_singletons_and_unchanged_members() -> None:
    """Only multi-session family members with missing or stale recency queue."""
    catalogue = [
        RawSession(id="solo", is_archived=False, last_message_at=9_000),
        RawSession(id="root-live", is_archived=False, last_message_at=2_000),
        RawSession(
            id="child-live",
            parent_session_id="root-live",
            is_archived=False,
            last_message_at=5_000,
        ),
        RawSession(id="root-arch", is_archived=True, last_message_at=6_000),
        RawSession(
            id="child-arch",
            parent_session_id="root-arch",
            is_archived=False,
            last_message_at=7_000,
        ),
    ]
    checked = {"removed": False, "recencyChecked": True, "recencyActivityEventId": 1}
    projections: list[dict[str, object]] = [
        {"sessionId": "solo", "removed": False, "lastActivityEventId": 1},
        {"sessionId": "root-live", "lastActivityEventId": 1, **checked},
        {"sessionId": "child-live", "lastActivityEventId": 2, **checked},
        {"sessionId": "root-arch", "removed": False, "lastActivityEventId": 1},
        {"sessionId": "child-arch", "removed": False, "lastActivityEventId": 1},
    ]
    selected = select_recency_candidates(
        projections, catalogue, checked_message_at={"root-live": 2_000.0}
    )
    assert [item.session_id for item in selected] == [
        "child-live",
        "child-arch",
        "root-arch",
    ], "Singletons and checked members skip; unarchived roots sort first."

    bumped = select_recency_candidates(
        projections, catalogue, checked_message_at={"root-live": 1_500.0}
    )
    assert any(item.session_id == "root-live" for item in bumped), (
        "Advancing lastMessageAt must trigger a fresh recency probe."
    )


@hyp.given(
    edges=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=5),
            st.one_of(st.none(), st.integers(min_value=0, max_value=6)),
        ),
        max_size=6,
        unique_by=operator.itemgetter(0),
    )
)
def test_family_resolution_is_order_independent(
    edges: list[tuple[int, int | None]],
) -> None:
    """Catalogue order never changes multi-session family grouping or cycle roots."""
    sessions = [
        RawSession(
            id=f"s-{node}",
            parent_session_id=f"s-{parent}" if parent is not None else None,
        )
        for node, parent in edges
    ]
    forward = resolve_multi_session_families(sessions)
    backward = resolve_multi_session_families(list(reversed(sessions)))
    assert forward == backward, (
        "Multi-session family resolution must not depend on catalogue ordering."
    )
    assert all(len(members) >= 2 for members in forward.values()), (
        "Single-session families must never enter multi-session family recency."
    )
