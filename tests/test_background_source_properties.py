"""Property contracts for retained background sources and bounded scans."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ishiban.background_policy import MAX_LIVE_STATUS_PROBES, rotating_live_candidates
from ishiban.background_schedule import (
    MAX_SCHEDULE_OFFSET,
    ScheduleScan,
    _checked_next_offset,
    _ScheduleListResponse,
)
from ishiban.background_state import BackgroundTaskLookup, BackgroundTaskTracker
from ishiban.protocol import ProtocolError

IDS = ("a", "b", "c", "d")
MEMBERS = st.frozensets(st.sampled_from(IDS))


@given(
    steps=st.lists(
        st.tuples(
            st.booleans(),
            MEMBERS,
            st.booleans(),
            MEMBERS,
            st.sampled_from(IDS),
            st.booleans(),
        ),
        min_size=1,
        max_size=30,
    )
)
def test_available_sources_replace_only_their_own_membership(
    steps: list[tuple[bool, frozenset[str], bool, frozenset[str], str, bool]],
) -> None:
    """Any unavailable source retains its last available ID set independently."""
    tracker = BackgroundTaskTracker()
    expected_automation: frozenset[str] = frozenset()
    expected_schedule: frozenset[str] = frozenset()
    expected_native: set[str] = set()
    for (
        automation_available,
        automation,
        schedule_available,
        schedule,
        native_id,
        is_active,
    ) in steps:
        tracker.update(
            BackgroundTaskLookup(
                automation_sessions=automation,
                schedule_sessions=schedule,
                automation_available=automation_available,
                schedule_available=schedule_available,
            )
        )
        if automation_available:
            expected_automation = automation
        if schedule_available:
            expected_schedule = schedule
        tracker.update_native_background(native_id, is_active=is_active)
        if is_active:
            expected_native.add(native_id)
        else:
            expected_native.discard(native_id)
        assert tracker.automation_sessions == expected_automation, (
            "Only a successful automation read may replace its members."
        )
        assert tracker.schedule_sessions == expected_schedule, (
            "Only a successful schedule read may replace its members."
        )
        for session_id in IDS:
            expected_sources = [
                source
                for source, members in (
                    ("automation", expected_automation),
                    ("schedule", expected_schedule),
                    ("native_background", expected_native),
                )
                if session_id in members
            ]
            actual_sources = tracker.sources_for(session_id)
            assert actual_sources == expected_sources, (
                "Every combination retains canonical source order."
            )
            assert len(actual_sources) == len(set(actual_sources)), (
                "One source cannot appear twice for a session."
            )


@given(count=st.integers(min_value=MAX_LIVE_STATUS_PROBES + 1, max_value=256))
def test_native_rotation_covers_every_eligible_member(count: int) -> None:
    """Bounded pages eventually visit all eligible native candidates."""
    ordered = [f"s-{index}" for index in range(count)]
    rotation = 0
    visited: set[str] = set()
    for _ in range((count + MAX_LIVE_STATUS_PROBES - 1) // MAX_LIVE_STATUS_PROBES):
        selected, rotation = rotating_live_candidates(ordered, rotation)
        assert len(selected) <= MAX_LIVE_STATUS_PROBES, (
            "One sweep cannot exceed its fixed native-status request cap."
        )
        visited.update(selected)
    assert visited == set(ordered), (
        "Rotation cannot permanently starve an eligible candidate."
    )


@given(
    current=st.integers(min_value=0, max_value=MAX_SCHEDULE_OFFSET),
    next_offset=st.integers(min_value=-1, max_value=MAX_SCHEDULE_OFFSET + 1),
)
@settings(max_examples=50)
def test_schedule_continuations_only_advance_inside_signed_offset_range(
    current: int, next_offset: int
) -> None:
    """A continuation cannot repeat, reverse or exceed the signed cap."""
    page = _ScheduleListResponse(schedules=[], next_offset=next_offset)
    if current < next_offset <= MAX_SCHEDULE_OFFSET:
        assert _checked_next_offset(page, current) == next_offset, (
            "A forward in-range continuation must remain available."
        )
    else:
        with pytest.raises(ProtocolError, match="continuation"):
            _checked_next_offset(page, current)


@given(first=MEMBERS, second=MEMBERS)
def test_multi_page_schedule_requires_two_agreeing_complete_sets(
    first: frozenset[str], second: frozenset[str]
) -> None:
    """An inconsistent fresh scan cannot publish mixed offset pages."""
    scan = ScheduleScan()
    assert not scan.accepts_complete(first, is_single_page=False), (
        "The first multi-page result needs independent verification."
    )
    accepted = scan.accepts_complete(second, is_single_page=False)
    assert accepted is (first == second), (
        "Only two agreeing complete sets may be published."
    )
    if first != second:
        assert scan.accepts_complete(second, is_single_page=False), (
            "A later agreeing scan must eventually publish."
        )
