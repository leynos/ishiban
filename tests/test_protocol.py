"""Observer validation fails closed before a partial journal can be exposed."""

from unittest import mock

import msgspec
import pytest

from ishiban import lody_source
from ishiban.protocol import (
    Catalogue,
    ProtocolError,
    StreamPosition,
    decode_catalogue,
    decode_event,
)


def event_line(**changes: object) -> bytes:
    """Build a valid ready record; for example, override its workspace identity.

    Returns
    -------
    bytes
        Encoded fixture envelope with the requested changes.
    """
    record = {
        "version": 1,
        "streamId": "stream",
        "sequence": 1,
        "observedAt": 1,
        "workspaceId": "workspace",
        "type": "ready",
    }
    record.update(changes)
    return msgspec.json.encode(record)


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2},
        {"workspaceId": "foreign"},
        {"sequence": 3},
        {"type": "error"},
        {"observedAt": -1},
        {"observedAt": 8_640_000_000_000_001},
    ],
)
def test_invalid_envelope_does_not_advance_position(changes: dict[str, object]) -> None:
    """Rejected messages cannot make a later event appear contiguous."""
    position = StreamPosition()
    with pytest.raises(ProtocolError):
        decode_event(event_line(**changes), "workspace", position)
    assert position.sequence == 0, (
        "Invalid input must leave the stream position unchanged."
    )


@pytest.mark.parametrize(
    "observed_at", [0, 8_640_000_000_000_000], ids=["epoch", "date-limit"]
)
def test_supported_timestamp_boundaries_advance_the_stream(observed_at: int) -> None:
    """Accept JavaScript Date limits, including the final millisecond."""
    position = StreamPosition()
    event = decode_event(event_line(observedAt=observed_at), "workspace", position)

    assert event.observed_at == observed_at, (
        "The accepted timestamp must be retained exactly."
    )
    assert (position.stream_id, position.sequence) == ("stream", 1), (
        "An accepted timestamp must advance the validated stream position."
    )


def test_stream_identity_cannot_change_within_a_child() -> None:
    """One process-local sequence belongs to one stream identity."""
    position = StreamPosition()
    decode_event(event_line(), "workspace", position)
    with pytest.raises(ProtocolError, match="identity changed"):
        decode_event(event_line(streamId="other", sequence=2), "workspace", position)


def test_incomplete_completion_is_rejected() -> None:
    """A terminal transition needs both turn identity and a known outcome."""
    with pytest.raises(ProtocolError):
        decode_event(
            event_line(type="turn.finished", sessionId="session", outcome="completed"),
            "workspace",
            StreamPosition(),
        )


def test_metadata_snapshot_can_omit_machine_identity() -> None:
    """The live CLI omits undefined machine IDs for one historical session."""
    line = event_line(
        type="snapshot",
        sessionId="session",
        session={
            "sessionId": "session",
            "archived": False,
            "state": "unknown",
            "source": "metadata",
            "freshness": "synced",
            "activeTurns": [],
        },
    )
    event = decode_event(line, "workspace", StreamPosition())
    assert event.session is not None, (
        "A metadata snapshot without a machine ID must still decode."
    )
    assert not event.session.machine_id, (
        "Missing machine identity must remain explicitly unknown."
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"sessionId": "another"},
        {"state": "broken"},
        {"source": "guessed"},
        {"freshness": "recent"},
        {"latestTurn": {"userTurnId": "turn", "state": "broken"}},
        {"activeTurns": [{"userTurnId": "", "state": "running"}]},
    ],
)
def test_invalid_session_fields_do_not_consume_a_stream_position(
    changes: dict[str, object],
) -> None:
    """Every session field family must validate before the stream advances."""
    session: dict[str, object] = {"sessionId": "session", **changes}
    position = StreamPosition()
    with pytest.raises(ProtocolError):
        decode_event(
            event_line(type="snapshot", sessionId="session", session=session),
            "workspace",
            position,
        )
    assert (position.stream_id, position.sequence) == (None, 0), (
        "Rejected session metadata or turns must not consume their envelope."
    )


@pytest.mark.parametrize("identities", [[""], ["session", "session"]])
def test_catalogue_rejects_missing_and_duplicate_session_ids(
    identities: list[str],
) -> None:
    """Catalogue reconciliation needs nonempty unique stable session identities."""
    data = msgspec.json.encode({
        "ok": True,
        "workspaceId": "workspace",
        "sessions": [{"id": identity} for identity in identities],
    })
    with pytest.raises(ProtocolError, match="missing or duplicate"):
        decode_catalogue(data)


def test_catalogue_decodes_session_family_and_creation_facts() -> None:
    """Retain the actual child link and its own creation time from Lody."""
    data = msgspec.json.encode({
        "ok": True,
        "workspaceId": "workspace",
        "sessions": [
            {"id": "root", "createdAt": "2026-10-28T14:37:17.051Z"},
            {
                "id": "child",
                "parentSessionId": "root",
                "createdAt": "2026-11-05T14:55:35.407Z",
                "lastMessageAt": 1794068844060,
                "agentConfigId": "config-a",
                "latestUserMsgId": "message-one",
            },
        ],
    })
    sessions = decode_catalogue(data).sessions
    assert sessions[0].parent_session_id is None, (
        "An omitted root parent must remain absent."
    )
    assert sessions[1].parent_session_id == "root", (
        "The child relationship must survive catalogue decoding."
    )
    assert (sessions[1].agent_config_id, sessions[1].latest_user_msg_id) == (
        "config-a",
        "message-one",
    ), "The event log needs both identifiers from the neutral session."
    assert sessions[0].agent_config_id is None, "An omitted configuration is unknown."
    assert sessions[1].created_at == "2026-11-05T14:55:35.407Z", (
        "Creation time must be retained independently of propagated message time."
    )


_INVALID_PAGE = r"^Catalogue response is not a successful workspace snapshot\.$"


@pytest.mark.parametrize(("ok", "workspace"), [(False, "w1"), (True, "")])
def test_invalid_catalogue_cannot_be_a_complete_empty_workspace(
    *, ok: bool, workspace: str
) -> None:
    """Reject failure and missing identity at both decoding and consumption."""
    data = msgspec.json.encode({"ok": ok, "workspaceId": workspace, "sessions": []})
    with pytest.raises(ProtocolError, match=_INVALID_PAGE):
        decode_catalogue(data)
    page = Catalogue(workspace_id=workspace, ok=ok, sessions=[])
    with pytest.raises(ProtocolError, match=_INVALID_PAGE):
        page.require_workspace("w1")


@pytest.mark.asyncio
@pytest.mark.parametrize(("ok", "workspace"), [(False, "w1"), (True, "")])
async def test_discovery_rejects_invalid_page_before_publication(
    monkeypatch: pytest.MonkeyPatch, *, ok: bool, workspace: str
) -> None:
    """An unsuccessful transport result must never reach a catalogue consumer."""
    page = Catalogue(workspace_id=workspace, ok=ok, sessions=[])
    read = mock.AsyncMock(return_value=page)
    monkeypatch.setattr(lody_source, "read_catalogue", read)
    with pytest.raises(ProtocolError, match=_INVALID_PAGE):
        await lody_source.LodySource("selector").discover()
    read.assert_awaited_once_with("selector", "lody")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        (Catalogue(workspace_id="w1", ok=False, sessions=[]), _INVALID_PAGE),
        (
            msgspec.DecodeError("private"),
            r"^Catalogue response is malformed\.$",
        ),
    ],
    ids=["unsuccessful", "malformed"],
)
async def test_offline_discovery_rejects_invalid_pages(
    monkeypatch: pytest.MonkeyPatch,
    outcome: Catalogue | msgspec.DecodeError,
    message: str,
) -> None:
    """Validate Lody's local cache as strictly as an online reply."""
    read = mock.AsyncMock(side_effect=[outcome])
    monkeypatch.setattr(lody_source, "read_catalogue", read)
    with pytest.raises(ProtocolError, match=message):
        await lody_source.LodySource("selector").discover_offline()
    read.assert_awaited_once_with("selector", "lody", offline=True)


def test_malformed_catalogue_translates_decoder_failure() -> None:
    """Keep raw input out of the public message and preserve the decoder cause."""
    with pytest.raises(
        ProtocolError, match=r"^Catalogue response is malformed\.$"
    ) as exc:
        decode_catalogue(b'{"private":')
    assert isinstance(exc.value.__cause__, msgspec.DecodeError), "Retain decoder cause."
