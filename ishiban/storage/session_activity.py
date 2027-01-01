"""Decode the stored facts whose change counts as an update to a session.

``ishiban.storage.quiet_rows`` uses them to build polling facts, and
``ishiban.storage.settled_sessions`` to key a final answer. Both must read a
projection in the same way, or an answer could outlive the facts it was given
for. ``activity_key`` owns the stored encoding. The queue decides which
transitions are finished turns, and runtime evidence versions final answers.

``session_events`` calls ``mark_finished_turn_in_place`` for each commit,
so that a turn's end is known even before the queue's first scan.
"""

import hashlib
import json
import typing as typ

from ishiban import runtime_evidence
from ishiban.background_policy import finite_timestamp
from ishiban.quiet_queue import SessionActivity, observed_turn_end
from ishiban.storage.projection_evidence import (
    private_execution_fence,
    projection_evidence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Private: ``ishiban.public_projection`` removes it.
FINISHED_TURN_KEY = "_finishedTurn"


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
    return json.dumps([turn.get(key) for key in keys], separators=(",", ":"))


def _active_revision(value: object) -> str | None:
    """Track sibling changes without sorting or keeping all turn identities.

    Summing digests modulo 2**256 makes order immaterial while counting
    repeated identities. The public preview revision omits assistant IDs,
    which can change independently of the user turn during a poll.

    Returns
    -------
    str or None
        A 64-character change detector, or None without any stored turns.
    """
    if not isinstance(value, list):
        return None
    total: int | None = None
    for turn in value:
        identity = _turn_identity(turn)
        if identity is None:
            continue
        digest = hashlib.sha256(identity.encode()).digest()
        total = ((total or 0) + int.from_bytes(digest)) % (1 << 256)
    return None if total is None else f"{total:064x}"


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
    latest = row.get("latestTurn")
    state = latest.get("state") if isinstance(latest, dict) else None
    return SessionActivity(
        turn_state=state if isinstance(state, str) else None,
        state=projection_evidence(row).state,
        turn=_turn_identity(latest),
        active_turns_revision=_active_revision(row.get("activeTurns")),
        last_message_at=_message_time(row.get("lastMessageAt")),
        fence=private_execution_fence(row),
        message_revision=projection_message_revision(row),
    )


def activity_key(activity: SessionActivity) -> str:
    """Encode an activity for the ``settled_sessions`` table.

    >>> facts = SessionActivity(state="unknown", turn=None, last_message_at=1.0)
    >>> activity_key(facts)
    '[2,"unknown",null,1.0,0,0]'

    Returns
    -------
    str
        Text that changes with every update, and with the rule for an answer.
    """
    facts: list[object] = [
        runtime_evidence.SETTLED_RULE,
        activity.state,
        activity.turn,
        activity.last_message_at,
        activity.fence,
        activity.message_revision,
    ]
    # Keep existing settled keys reusable for rows with no active turns.
    if activity.active_turns_revision:
        facts.append(activity.active_turns_revision)
    return json.dumps(facts, separators=(",", ":"))


def mark_finished_turn_in_place(
    previous: cabc.Mapping[str, object] | None, projection: dict[str, object]
) -> None:
    """Record a turn that this observer generation saw end.

    A change between generations is left out. It can be of any age, because a
    new generation replays what happened while nobody was watching.
    """
    if previous is None:
        return
    after = session_activity(projection)
    if observed_turn_end(
        session_activity(previous),
        after,
        projection_evidence(previous).evidence_generation,
        projection_evidence(projection).evidence_generation,
    ):
        projection[FINISHED_TURN_KEY] = after.turn
