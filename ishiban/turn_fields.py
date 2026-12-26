"""Encode the public turn shape shared by projections and visible history.

The journal writer stores this shape, so snapshots, replay and session detail
serve it unchanged. The history route renders retained turns through it too.
"""

import typing as typ

if typ.TYPE_CHECKING:
    from ishiban import domain

MAX_TURN_ERROR_CHARS = 4096
_MAX_SAFE_INTEGER = (1 << 53) - 1


def _is_safe_duration(value: object) -> bool:
    """Return whether ``value`` is a JavaScript-safe non-negative integer.

    Returns
    -------
    bool
        ``True`` only for non-bool integers within ``0..2**53 - 1``.
    """
    if not isinstance(value, int) or isinstance(value, bool):
        return False
    return 0 <= value <= _MAX_SAFE_INTEGER


def encode_turn_fields(
    turn: domain.Turn, *, include_empty_error: bool = False
) -> dict[str, object]:
    """Encode public turn facts for projections and retained history.

    For example, absent duration and assistant identity omit those JSON keys.
    Durations outside JavaScript's safe integer range (``0..2**53 - 1``) are
    also omitted so ``TurnSchema`` never rejects the whole snapshot.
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
    if _is_safe_duration(turn.duration_ms):
        projection["durationMs"] = turn.duration_ms
    error = turn.error
    if turn.state != "failed":
        return projection
    if not isinstance(error, str):
        return projection
    if error or include_empty_error:
        projection["error"] = error[:MAX_TURN_ERROR_CHARS]
    return projection
