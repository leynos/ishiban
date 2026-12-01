"""Execution-watermark eligibility is a pure runtime-evidence decision."""

import dataclasses as dc

import pytest

from ishiban.domain import Envelope, ObservedSession
from ishiban.runtime_evidence import advances_execution_watermark


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class WatermarkCase:
    """Describe one direct envelope and its expected eligibility.

    For example, a turn start with an empty identity still qualifies because
    the rule checks presence, not emptiness.
    """

    event_type: str
    expected: bool
    session: ObservedSession | None = None
    session_id: str | None = "s1"
    user_turn_id: str | None = None


def _observed(*, source: str, state: str) -> ObservedSession:
    """Build an attached session with the requested provenance and state.

    Returns
    -------
    ObservedSession
        One session projection carrying only the evidence fields under test.
    """
    return ObservedSession(session_id="s1", source=source, state=state)


def _watermark_event(case: WatermarkCase) -> Envelope:
    """Build one direct envelope for a watermark eligibility decision.

    Returns
    -------
    Envelope
        A version-one event with the requested type and attached evidence.
    """
    return Envelope(
        version=1,
        stream_id="stream",
        sequence=1,
        observed_at=95,
        workspace_id="w1",
        type=case.event_type,
        session_id=case.session_id,
        session=case.session,
        user_turn_id=case.user_turn_id,
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            WatermarkCase(event_type="turn.started", expected=True, user_turn_id="u1"),
            id="named-start",
        ),
        pytest.param(
            WatermarkCase(event_type="turn.finished", expected=True, user_turn_id="u1"),
            id="named-finish",
        ),
        pytest.param(
            WatermarkCase(
                event_type="turn.started",
                expected=False,
                session_id=None,
                user_turn_id="u1",
            ),
            id="turn-no-session",
        ),
        pytest.param(
            WatermarkCase(event_type="turn.started", expected=False, user_turn_id=None),
            id="turn-no-identity",
        ),
        pytest.param(
            WatermarkCase(
                event_type="turn.started",
                expected=True,
                session_id="",
                user_turn_id="",
            ),
            id="turn-empty-ids",
        ),
        pytest.param(
            WatermarkCase(
                event_type="turn.finished",
                expected=True,
                session=_observed(source="metadata", state="unknown"),
                user_turn_id="u1",
            ),
            id="turn-precedes-session-rule",
        ),
        pytest.param(
            WatermarkCase(
                event_type="turn.started",
                expected=False,
                session=_observed(source="persisted", state="running"),
                user_turn_id=None,
            ),
            id="turn-branch-rejects-missing-identity",
        ),
        pytest.param(
            WatermarkCase(
                event_type="snapshot",
                expected=True,
                session=_observed(source="persisted", state="running"),
            ),
            id="persisted-known",
        ),
        pytest.param(
            WatermarkCase(
                event_type="snapshot",
                expected=False,
                session=_observed(source="persisted", state="unknown"),
            ),
            id="persisted-unknown",
        ),
        pytest.param(
            WatermarkCase(
                event_type="session.changed",
                expected=False,
                session=_observed(source="metadata", state="running"),
            ),
            id="metadata-known",
        ),
        pytest.param(
            WatermarkCase(
                event_type="session.changed",
                expected=False,
                session=_observed(source="metadata", state="unknown"),
            ),
            id="metadata-unknown",
        ),
        pytest.param(
            WatermarkCase(event_type="snapshot", expected=False), id="no-session"
        ),
        pytest.param(
            WatermarkCase(
                event_type="session.removed",
                expected=True,
                session=_observed(source="persisted", state="waiting"),
            ),
            id="removal-with-evidence",
        ),
        pytest.param(
            WatermarkCase(event_type="session.removed", expected=False),
            id="removal-without-evidence",
        ),
        pytest.param(
            WatermarkCase(event_type="ready", expected=False),
            id="ready-without-evidence",
        ),
        pytest.param(
            WatermarkCase(
                event_type="ready",
                expected=True,
                session=_observed(source="persisted", state="idle"),
            ),
            id="ready-with-evidence",
        ),
        pytest.param(
            WatermarkCase(
                event_type="error",
                expected=True,
                session=_observed(source="persisted", state="waiting"),
            ),
            id="error-with-evidence",
        ),
    ],
)
def test_execution_watermark_eligibility(case: WatermarkCase) -> None:
    """Turn identities and attached persisted known evidence qualify."""
    assert advances_execution_watermark(_watermark_event(case)) is case.expected, (
        f"{case.event_type} eligibility must match the ADR 004 watermark rule."
    )
