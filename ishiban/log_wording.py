"""Word an event log transition for the person reading the timeline.

``ishiban.event_log`` classifies transitions as facts. ``storage.event_log``
stores this wording beside each entry, so ``/log`` shows it and search matches
it.
"""

import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.event_log import Change


def describe(change: Change) -> str:
    """Put one transition into words, for example a started turn.

    Returns
    -------
    str
        The entry's detail text.
    """
    match change.kind:
        case "create":
            return "First observed"
        case "archive":
            return "Observed archived"
        case "send":
            return f"Turn started · {change.turn}"
        case "steer":
            return f"New input during turn · {change.turn}"
        case "turn-end":
            return f"{change.outcome} · {change.turn}"
        case "error":
            return change.error or f"Failed turn · {change.turn}"
