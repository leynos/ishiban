"""Encode shared public turn fields for projections and retained history."""

import typing as typ

if typ.TYPE_CHECKING:
    from ishiban import domain


def encode_turn_fields(
    turn: domain.Turn, *, include_empty_error: bool = False
) -> dict[str, object]:
    """Encode public turn facts for projections and retained history.

    For example, absent duration and assistant identity omit those JSON keys.
    Retained history can preserve an empty stored error string when requested.

    Returns
    -------
    dict[str, object]
        Required identity and state with only available optional fields.
    """
    projection: dict[str, object] = {
        "userTurnId": turn.user_turn_id,
        "state": turn.state,
    }
    if turn.assistant_turn_id is not None:
        projection["assistantTurnId"] = turn.assistant_turn_id
    if turn.duration_ms is not None:
        projection["durationMs"] = turn.duration_ms
    error = turn.error
    if turn.state != "failed":
        return projection
    if not isinstance(error, str):
        return projection
    if error or include_empty_error:
        projection["error"] = error[:4096]
    return projection
