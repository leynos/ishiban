"""Generate targeted reconciliation policies across optional evidence fields."""

from hypothesis import given
from hypothesis import strategies as st

from ishiban import runtime_evidence
from ishiban.domain import ObservedSession, Turn


@given(
    previous=st.builds(
        runtime_evidence.TargetedProjectionEvidence,
        machine_id=st.one_of(st.none(), st.text(max_size=12)),
        title=st.one_of(st.none(), st.text(max_size=12)),
        archived=st.one_of(st.none(), st.booleans()),
        latest_turn_state=st.one_of(
            st.none(), st.sampled_from(["running", "completed", "failed"])
        ),
    ),
    has_observed_turn=st.booleans(),
)
def test_targeted_reconciliation_preserves_known_metadata_and_failure(
    previous: runtime_evidence.TargetedProjectionEvidence,
    *,
    has_observed_turn: bool,
) -> None:
    """Only absent prior fields may be replaced by the targeted observation."""
    observed = ObservedSession(
        session_id="s1",
        machine_id="observed-machine",
        title="Observed title",
        archived=True,
        state="idle",
        source="persisted",
        freshness="synced",
        latest_turn=Turn("t1", "completed") if has_observed_turn else None,
    )
    result = runtime_evidence.reconcile_targeted_evidence(previous, observed)
    if previous.latest_turn_state == "failed" and not has_observed_turn:
        assert result is None, "Missing turn evidence cannot erase stored failure."
        return
    assert result is not None, "All other generated evidence remains eligible."
    assert result.machine_id == (
        previous.machine_id if previous.machine_id is not None else observed.machine_id
    ), "Known machine identity must win."
    assert result.title == (
        previous.title if previous.title is not None else observed.title
    ), "Known title must win."
    assert result.archived is (
        previous.archived if previous.archived is not None else observed.archived
    ), "Known archive state must win."


@given(
    projection=st.builds(
        runtime_evidence.ProjectionEvidence,
        removed=st.booleans(),
        state=st.sampled_from(["running", "pending", "waiting", "idle", "unknown"]),
        evidence_generation=st.one_of(st.none(), st.integers(min_value=1, max_value=3)),
        activity_watermark=st.one_of(st.none(), st.integers(min_value=1, max_value=3)),
    ),
    expected_activity_event_id=st.one_of(
        st.none(), st.integers(min_value=1, max_value=3)
    ),
)
def test_stale_active_guard_matches_independent_evidence_oracle(
    projection: runtime_evidence.ProjectionEvidence,
    *,
    expected_activity_event_id: int | None,
) -> None:
    """State, generation, removal and optional watermark jointly fence writes."""
    expected = (
        not projection.removed
        and projection.state in {"running", "pending", "waiting"}
        and projection.evidence_generation != 2
        and (
            expected_activity_event_id is None
            or (
                projection.activity_watermark is not None
                and projection.activity_watermark == expected_activity_event_id
            )
        )
    )
    assert (
        runtime_evidence.is_stale_active_projection(
            projection,
            generation=2,
            expected_activity_event_id=expected_activity_event_id,
        )
        is expected
    ), "The generated guard must match the independent predicate."
