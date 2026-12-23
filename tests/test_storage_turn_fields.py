"""Keep the shared turn encoder within the browser's accepted field bounds."""

import typing as typ

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from ishiban.domain import Turn
from ishiban.storage.turn_fields import encode_turn_fields

MAX_SAFE_INTEGER = 2**53 - 1


@pytest.mark.parametrize(
    ("turn", "keeps_empty", "expected"),
    [
        pytest.param(Turn("t", "failed", error=""), False, {}, id="empty-dropped"),
        pytest.param(
            Turn("t", "failed", error=""), True, {"error": ""}, id="empty-kept"
        ),
        pytest.param(
            Turn("t", "completed", error="Old"), True, {}, id="only-failures-report"
        ),
        pytest.param(
            Turn("t", "failed", error="x" * 5000),
            False,
            {"error": "x" * 4096},
            id="long-truncated",
        ),
        pytest.param(
            Turn("t", "running", assistant_turn_id="a", duration_ms=0),
            False,
            {"assistantTurnId": "a", "durationMs": 0},
            id="zero-duration",
        ),
    ],
)
def test_optional_fields(
    turn: Turn, expected: dict[str, object], *, keeps_empty: bool
) -> None:
    """Each optional field appears only when its own rule allows it."""
    encoded = encode_turn_fields(turn, include_empty_error=keeps_empty)
    assert encoded == {"userTurnId": "t", "state": turn.state, **expected}, (
        "Publish the identity, the state and only the permitted fields."
    )


@example(duration=True)
@example(duration=False)
@example(duration=-1)
@example(duration=MAX_SAFE_INTEGER)
@example(duration=MAX_SAFE_INTEGER + 1)
@given(
    duration=st.none()
    | st.booleans()
    | st.floats()
    | st.integers(min_value=-5, max_value=5)
    | st.integers(min_value=MAX_SAFE_INTEGER - 5, max_value=MAX_SAFE_INTEGER + 5)
    | st.integers()
)
def test_only_safe_integer_durations_are_published(duration: object) -> None:
    """A browser must never receive a duration that it would reject."""
    turn = Turn("t", "completed", duration_ms=typ.cast("int | None", duration))
    encoded = encode_turn_fields(turn)
    is_safe = type(duration) is int and 0 <= duration <= MAX_SAFE_INTEGER
    assert ("durationMs" in encoded) == is_safe, "Omit every unsafe duration."
    if is_safe:
        assert encoded["durationMs"] == duration, "Keep a safe duration unchanged."


@given(
    error=st.text(max_size=50)
    | st.text(min_size=1, max_size=3).map(lambda part: part * 4096),
    keeps_empty=st.booleans(),
)
def test_failure_text_is_a_bounded_prefix(error: str, *, keeps_empty: bool) -> None:
    """A failure keeps its opening text, with empty text only on request."""
    encoded = encode_turn_fields(
        Turn("t", "failed", error=error), include_empty_error=keeps_empty
    )
    if not error and not keeps_empty:
        assert "error" not in encoded, "Drop an empty error by default."
    else:
        assert encoded["error"] == error[:4096], "Bound the failure text."
