"""Decode the stored facts whose change counts as an update to a session.

``ishiban.storage.quiet_rows`` uses them to build polling facts, and
``ishiban.storage.settled_sessions`` to key a final answer. Both must read a
projection in the same way, or an answer could outlive the facts it was given
for. ``activity_key`` owns the stored encoding.
"""

import json
import typing as typ

from ishiban.background_policy import finite_timestamp
from ishiban.quiet_queue import SessionActivity
from ishiban.storage.projection_evidence import (
    private_execution_fence,
    projection_evidence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _turn_identity(turn: object) -> str | None:
    """Reduce the latest turn to the facts that change when a turn finishes.

    The duration is left out because a replay can report it again with another
    value.

    Returns
    -------
    str or None
        The turn's identities and state, or None without a stored turn.
    """
    if not isinstance(turn, dict):
        return None
    keys = ("userTurnId", "assistantTurnId", "state")
    return "\x1f".join(str(turn.get(key)) for key in keys)


def _message_time(value: object) -> float | None:
    """Accept only a finite, non-boolean stored message time.

    Returns
    -------
    float or None
        Epoch milliseconds.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return finite_timestamp(value)


def session_activity(row: cabc.Mapping[str, object]) -> SessionActivity:
    """Read one projection's activity.

    Returns
    -------
    SessionActivity
        Equal for two rows only when no update came between them. The
        execution fence separates a session from its rediscovered self, and
        the message revision separates equal times with a change between them.
    """
    return SessionActivity(
        state=projection_evidence(row).state,
        turn=_turn_identity(row.get("latestTurn")),
        last_message_at=_message_time(row.get("lastMessageAt")),
        fence=private_execution_fence(row),
        message_revision=projection_message_revision(row),
    )


def activity_key(activity: SessionActivity) -> str:
    """Encode an activity for the ``settled_sessions`` table.

    >>> facts = SessionActivity(state="unknown", turn=None, last_message_at=1.0)
    >>> activity_key(facts)
    '["unknown",null,1.0,0,0]'

    Returns
    -------
    str
        Text that changes with every update.
    """
    facts = [
        activity.state,
        activity.turn,
        activity.last_message_at,
        activity.fence,
        activity.message_revision,
    ]
    return json.dumps(facts, separators=(",", ":"))
