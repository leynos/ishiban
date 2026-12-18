"""Guard the pure read classifier and projection decoding of stale-active policy."""

import typing as typ

import pytest
from stale_active_reader_support import idle_observation

from ishiban.stale_active_read import (
    EligibleReconcileRead,
    IneligibleRead,
    ObservedRead,
    RejectedReconcileRead,
    UnavailableRead,
    classify_reconcile_read,
)
from ishiban.storage.projection_evidence import (
    candidate_projections,
    projection_activity_watermark,
    projection_evidence,
    targeted_projection_evidence,
)

if typ.TYPE_CHECKING:
    from ishiban.stale_active_read import ReadOutcome


@pytest.mark.parametrize(
    ("read", "kind", "reason"),
    [
        (ObservedRead(idle_observation()), "eligible", None),
        (ObservedRead(idle_observation(freshness="stale")), "rejected", "not_synced"),
        (IneligibleRead(), "rejected", "ineligible"),
        (UnavailableRead(), "rejected", "unavailable"),
    ],
    ids=["synced", "not-synced", "ineligible", "unavailable"],
)
def test_classify_reconcile_read_maps_each_outcome(
    read: ReadOutcome, kind: str, reason: str | None
) -> None:
    """Each typed read outcome maps to exactly one classified decision."""
    decision = classify_reconcile_read(read)
    if kind == "eligible":
        assert isinstance(decision, EligibleReconcileRead), (
            "A synced observation must be eligible for a guarded commit."
        )
        assert decision.observed.freshness == "synced", (
            "The eligible observation must retain its synced freshness."
        )
        return
    assert isinstance(decision, RejectedReconcileRead), (
        "A non-synced outcome must be rejected before the publication fence."
    )
    assert decision.reason == reason, "The rejection reason must be exact."


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"lastActivityEventId": 7}, 7),
        ({"lastActivityEventId": True}, None),
        ({"lastActivityEventId": "7"}, None),
        ({"lastActivityEventId": None}, None),
        ({}, 0),
    ],
    ids=["int", "bool", "text", "null", "absent"],
)
def test_projection_activity_watermark_rejects_malformed_values(
    row: dict[str, object], expected: int | None
) -> None:
    """Only a stored integer watermark is admitted; booleans are not integers."""
    assert projection_activity_watermark(row) == expected, (
        "Only a stored integer watermark may be admitted."
    )


@pytest.mark.parametrize(
    ("row", "generation"),
    [
        ({"lastEvidenceGeneration": 3}, 3),
        ({"lastEvidenceGeneration": True}, None),
        ({"lastEvidenceGeneration": "3"}, None),
        ({"lastEvidenceGeneration": None}, None),
    ],
    ids=["int", "bool", "text", "null"],
)
def test_projection_evidence_rejects_malformed_generation(
    row: dict[str, object], generation: int | None
) -> None:
    """A boolean or text evidence generation is malformed, not an integer."""
    assert projection_evidence(row).evidence_generation == generation, (
        "Only a stored integer evidence generation may be admitted."
    )


def test_projection_evidence_defaults_missing_fields() -> None:
    """An absent projection decodes to explicit, non-active defaults."""
    evidence = projection_evidence({})
    assert evidence.removed is False, "A missing removed flag must not read as removed."
    assert evidence.state == "unknown", "A missing state must read as unknown."
    assert evidence.evidence_generation is None, (
        "A missing evidence generation must stay absent."
    )
    assert evidence.activity_watermark == 0, "A missing watermark must default to zero."


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (
            {
                "machineId": "m",
                "title": "t",
                "archived": True,
                "latestTurn": {"state": "x"},
            },
            ("m", "t", True, "x"),
        ),
        (
            {"machineId": 1, "title": 2, "archived": "yes", "latestTurn": []},
            (None, None, None, None),
        ),
        ({}, (None, None, None, None)),
    ],
    ids=["well-formed", "malformed", "absent"],
)
def test_targeted_projection_evidence_validates_optional_metadata(
    row: dict[str, object], expected: tuple[object, ...]
) -> None:
    """Malformed optional metadata stays absent rather than leaking through."""
    evidence = targeted_projection_evidence(row)
    assert (
        evidence.machine_id,
        evidence.title,
        evidence.archived,
        evidence.latest_turn_state,
    ) == expected, "Malformed optional metadata must stay absent."


@pytest.mark.parametrize(
    ("raw_sessions", "expected"),
    [
        ([{"sessionId": "s1"}, {"sessionId": 2}, "text", {"noid": 1}], ["s1"]),
        ({"sessionId": "s1"}, []),
        (None, []),
        ("sessions", []),
    ],
    ids=["mixed", "mapping", "null", "text"],
)
def test_candidate_projections_skip_malformed_entries(
    raw_sessions: object, expected: list[str]
) -> None:
    """Only list rows with a string session identity become candidates."""
    projections = candidate_projections(raw_sessions)
    assert [projection.session_id for projection in projections] == expected, (
        "Only rows with a string session identity become candidates."
    )
