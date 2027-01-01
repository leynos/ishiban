"""Accept Lody's session records that leave out the inner identity (#233)."""

import msgspec
import pytest

from ishiban.protocol import ProtocolError, StreamPosition, decode_event
from ishiban.storage.projections import apply_observation

_KNOWN = {"sessionId": "s1", "machineId": "m1", "title": "Known title"}


def _line(sequence: int, **session: object) -> bytes:
    """Encode one session change with the given inner facts.

    Returns
    -------
    bytes
        A record as the observer would print it.
    """
    return msgspec.json.encode({
        "version": 1,
        "streamId": "stream",
        "sequence": sequence,
        "observedAt": sequence,
        "workspaceId": "w1",
        "type": "session.changed",
        "sessionId": "s1",
        "session": {
            "archived": False,
            "state": "running",
            "source": "persisted",
            "freshness": "synced",
            "activeTurns": [],
            **session,
        },
    })


def test_the_record_names_a_session_without_an_inner_id() -> None:
    """The stream continues, with the identity from the record itself."""
    position = StreamPosition()
    event = decode_event(_line(1), "w1", position)
    assert event.session is not None, "The record carries a session."
    assert event.session.session_id == "s1", "Use the record's own identity."
    assert position.sequence == 1, "The stream moves on."


@pytest.mark.parametrize("inner", ["s2", ""])
def test_a_contradicting_inner_id_is_still_rejected(inner: str) -> None:
    """Only an absent identity is taken from the record."""
    with pytest.raises(ProtocolError, match="does not match the event"):
        decode_event(_line(1, sessionId=inner), "w1", StreamPosition())


def test_a_partial_record_keeps_the_known_title_and_machine() -> None:
    """New activity is stored without erasing what Lody left out."""
    position, projection = StreamPosition(), None
    for raw in (_line(1, **_KNOWN | {"state": "idle"}), _line(2)):
        session = decode_event(raw, "w1", position).session
        assert session is not None, "The record carries a session."
        projection = apply_observation(projection, session, 1, position.sequence)
    assert projection is not None, "Both records were applied."
    assert projection["state"] == "running", "The new activity counts."
    assert projection["title"] == "Known title", "Keep the title."
    assert projection["machineId"] == "m1", "Keep the machine."
