"""Selection tests for bounded stale-active reconciliation candidates."""

import dataclasses as dc
import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ishiban import runtime_evidence, stale_active_candidates, stale_active_reconciler

type _GeneratedRow = tuple[str, str | None, int, bool, int]


def _selection_inputs(
    rows: list[_GeneratedRow],
) -> tuple[
    dict[str, _GeneratedRow],
    list[stale_active_candidates.CandidateProjection],
    list[stale_active_candidates.IdleCatalogueRow],
]:
    """Build matching typed projections and idle rows from generated facts.

    Returns
    -------
    tuple of dict, list, and list
        Source facts, typed projections, and verified idle catalogue rows.
    """
    by_id = {f"s-{idx:03d}": row for idx, row in enumerate(rows)}
    projections = [
        stale_active_candidates.CandidateProjection(
            sid,
            runtime_evidence.ProjectionEvidence(
                removed=False,
                state=row[0],
                evidence_generation=row[2],
                activity_watermark=idx + 1,
            ),
            enrichment_fence_id=idx + 1,
        )
        for idx, (sid, row) in enumerate(by_id.items())
    ]
    catalogue = [
        stale_active_candidates.IdleCatalogueRow(sid, row[3], row[4])
        for sid, row in by_id.items()
        if row[1] == "idle"
    ]
    return by_id, projections, catalogue


def test_rotating_second_page_keeps_unarchived_priority() -> None:
    """Later archived work remains last within a rotated bounded sweep."""
    planner = stale_active_candidates.CandidatePlanner()
    projections = [
        stale_active_candidates.CandidateProjection(
            f"s-{index:03d}",
            runtime_evidence.ProjectionEvidence(
                removed=False,
                state="running",
                evidence_generation=1,
                activity_watermark=index + 1,
            ),
            enrichment_fence_id=index + 1,
        )
        for index in range(stale_active_reconciler.MAX_STALE_ACTIVE_RECONCILES + 1)
    ]
    catalogue = [
        stale_active_candidates.IdleCatalogueRow(
            f"s-{index:03d}",
            is_archived=index == stale_active_reconciler.MAX_STALE_ACTIVE_RECONCILES,
            last_message_at=float(index),
        )
        for index in range(stale_active_reconciler.MAX_STALE_ACTIVE_RECONCILES + 1)
    ]
    first = planner.advance_next_page(projections, catalogue, generation=2)
    second = planner.advance_next_page(projections, catalogue, generation=2)
    assert len(first) == stale_active_reconciler.MAX_STALE_ACTIVE_RECONCILES, (
        "The first sweep must retain the per-sweep cap."
    )
    assert any(item.is_archived for item in second), (
        "Rotation must still reach the archived candidate that the first page missed."
    )
    assert [item.is_archived for item in second] == sorted(
        item.is_archived for item in second
    ), "Each rotated sweep must schedule unarchived candidates first."


@settings(deadline=None)
@given(
    rows=st.lists(
        st.tuples(st.booleans(), st.integers(min_value=0, max_value=1_000_000)),
        min_size=0,
        max_size=3 * stale_active_candidates.MAX_STALE_ACTIVE_RECONCILES,
    )
)
def test_rotating_planner_covers_every_eligible_candidate_within_page_count(
    rows: list[tuple[bool, int]],
) -> None:
    """Every eligible identity is selected within its bounded sweep count."""
    planner = stale_active_candidates.CandidatePlanner()
    generated: list[_GeneratedRow] = [
        ("running", "idle", 1, is_archived, last_message_at)
        for is_archived, last_message_at in rows
    ]
    _by_id, projections, catalogue = _selection_inputs(generated)
    seen = _take_bounded_pages(planner, projections, catalogue)
    assert seen == {item.session_id for item in projections}, (
        "Rotation must reach every eligible identity within the page count."
    )
    _assert_offset_tracks_selection(planner, is_empty=not rows)


def _take_bounded_pages(
    planner: stale_active_candidates.CandidatePlanner,
    projections: list[stale_active_candidates.CandidateProjection],
    catalogue: list[stale_active_candidates.IdleCatalogueRow],
) -> set[str]:
    """Collect one full rotation while checking each page's bounds.

    Returns
    -------
    set[str]
        Identities reached within the required number of sweeps.
    """
    seen: set[str] = set()
    sweep_count = max(
        1,
        math.ceil(
            len(projections) / stale_active_candidates.MAX_STALE_ACTIVE_RECONCILES
        ),
    )
    for _ in range(sweep_count):
        page = planner.advance_next_page(projections, catalogue, generation=2)
        assert len(page) <= stale_active_candidates.MAX_STALE_ACTIVE_RECONCILES, (
            "Every sweep must obey the candidate cap."
        )
        assert [item.is_archived for item in page] == sorted(
            item.is_archived for item in page
        ), "Each sweep must prioritize unarchived candidates."
        seen.update(item.session_id for item in page)
    return seen


def _assert_offset_tracks_selection(
    planner: stale_active_candidates.CandidatePlanner, *, is_empty: bool
) -> None:
    """Check the command mutates offset only when eligible work exists."""
    if is_empty:
        assert planner.offset == 0, (
            "An empty eligible set must not advance the planner."
        )
    else:
        assert planner.offset > 0, "Taking a nonempty page is a state-changing command."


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


def _assert_selected_candidate(
    item: stale_active_candidates.StaleActiveCandidate,
    by_id: dict[str, tuple[str, str | None, int, bool, int]],
) -> None:
    """Check each selected identity against its generated catalogue facts."""
    row = by_id[item.session_id]
    assert row[0] in runtime_evidence.STALE_ACTIVE_STATES, (
        "Only stale active states qualify."
    )
    assert row[1] == "idle", "Catalogue must contradict stale state with idle."
    assert row[2] != 2, "Current-generation evidence must not be selected."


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
        max_size=stale_active_reconciler.MAX_STALE_ACTIVE_RECONCILES + 15,
    )
)
def test_select_stale_active_candidates_bounds_and_prioritizes_unarchived(
    rows: list[_GeneratedRow],
) -> None:
    """Selection enforces bound, idle-catalogue check, and unarchived-first order."""
    by_id, projections, catalogue = _selection_inputs(rows)
    selected = stale_active_reconciler.select_stale_active_candidates(
        projections, catalogue, generation=2
    )
    assert len(selected) <= stale_active_reconciler.MAX_STALE_ACTIVE_RECONCILES, (
        "Candidate list must respect the per-sweep bound."
    )
    eligible = any(
        row[0] in runtime_evidence.STALE_ACTIVE_STATES
        and row[1] == "idle"
        and row[2] != 2
        for row in by_id.values()
    )
    assert bool(selected) is eligible, "Every eligible nonempty set must select a row."
    for item in selected:
        _assert_selected_candidate(item, by_id)
    archived_flags = [item.is_archived for item in selected]
    assert archived_flags == sorted(archived_flags), (
        "Unarchived sessions must precede archived sessions."
    )


@pytest.mark.parametrize(
    "last_message_at",
    [float("nan"), float("inf"), -float("inf"), None],
    ids=["nan", "inf", "neg-inf", "null"],
)
def test_adapter_idle_catalogue_rows_collapse_nonfinite_recency(
    last_message_at: float | None,
) -> None:
    """The wire adapter validates and collapses recency into domain rows."""
    from ishiban.live_background_probe import idle_catalogue_rows
    from ishiban.observation import DiscoveredSession as RawSession
    from ishiban.observation import SessionStatus as RawSessionStatus

    rows = idle_catalogue_rows([
        RawSession(
            id="s1",
            last_message_at=last_message_at,
            status=RawSessionStatus(type="idle"),
        ),
        RawSession(
            id="s2",
            last_message_at=1_796_840_000_000,
            status=RawSessionStatus(type="running"),
        ),
    ])
    assert len(rows) == 1, "Only idle wire rows become candidate inputs."
    assert rows[0].session_id == "s1", "The adapter keeps the idle session identity."
    assert math.isclose(rows[0].last_message_at, 0.0), (
        "A non-finite or absent recency must collapse to 0.0."
    )
