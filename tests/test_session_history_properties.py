"""Generated visible-history frames and cache transitions keep their bounds."""

import asyncio
import collections
import dataclasses as dc
import json
import types
import typing as typ
from unittest import mock

import msgspec
import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ishiban import session_history
from ishiban.cache_entries import fresh_cache_entry
from ishiban.history_facts import HistoryMessage, SessionHistory
from ishiban.lody_history import HistoryResponse, history_facts
from ishiban.protocol import ProtocolError
from ishiban.session_history import HistoryKey, SessionHistoryReader
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.session_reads import SessionReads

if typ.TYPE_CHECKING:
    from ishiban.session_read_ports import SessionQueries


@dc.dataclass(frozen=True, slots=True)
class HistoryCase:
    """One generated combination of identity and visible-message counts."""

    count: int
    total: int
    returned: int
    is_ok: bool
    is_foreign_workspace: bool
    is_foreign_session: bool


def touch_cache(
    reader: SessionHistoryReader,
    expected: collections.OrderedDict[HistoryKey, None],
    key: HistoryKey,
    frame: ReadResult[SessionHistory],
) -> None:
    """Apply one selection to both the worker cache and its LRU oracle."""
    if key in expected:
        assert fresh_cache_entry(reader._recent, key, now=100.0) is not None, (
            "An unexpired selected revision must remain readable."
        )
        expected.move_to_end(key)
        return
    reader._remember(key, frame)
    expected[key] = None
    if len(expected) > 8:
        expected.popitem(last=False)


@given(
    role=st.sampled_from(["user", "assistant", "system", "tool"]),
    prose=st.text(max_size=80),
)
def test_history_json_parser_accepts_visible_roles_without_private_author(
    role: str, prose: str
) -> None:
    """Decoded visible messages cannot carry an unknown role or private author ID."""
    raw = json.dumps({
        "ok": True,
        "workspaceId": "w1",
        "sessionId": "child",
        "total": 1,
        "returned": 1,
        "entries": [
            {
                "index": 0,
                "id": "message",
                "role": role,
                "text": prose,
                "author": {"name": "Agent", "turnId": "turn", "userId": "private"},
            }
        ],
    }).encode()
    if role == "tool":
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(raw, type=HistoryResponse)
    else:
        parsed = msgspec.json.decode(raw, type=HistoryResponse)
        history_facts(parsed, "w1", "child")
        assert parsed.entries[0].text == prose, (
            "Visible text must survive JSON parsing."
        )
        assert msgspec.to_builtins(parsed.entries[0].author) == {
            "name": "Agent",
            "turnId": "turn",
        }, "Unrecognized private author fields must not enter the viewer frame."


@example(
    case=HistoryCase(
        count=0,
        total=0,
        returned=0,
        is_ok=True,
        is_foreign_workspace=False,
        is_foreign_session=False,
    )
)
@example(
    case=HistoryCase(
        count=250,
        total=250,
        returned=250,
        is_ok=True,
        is_foreign_workspace=False,
        is_foreign_session=False,
    )
)
@example(
    case=HistoryCase(
        count=251,
        total=251,
        returned=251,
        is_ok=True,
        is_foreign_workspace=False,
        is_foreign_session=False,
    )
)
@settings(max_examples=60, deadline=None)
@given(
    case=st.builds(
        HistoryCase,
        count=st.integers(min_value=0, max_value=252),
        total=st.integers(min_value=0, max_value=255),
        returned=st.integers(min_value=0, max_value=255),
        is_ok=st.booleans(),
        is_foreign_workspace=st.booleans(),
        is_foreign_session=st.booleans(),
    ),
)
def test_history_identity_and_count_bounds(case: HistoryCase) -> None:
    """Only a matching identity and coherent bounded count are accepted."""
    frame = HistoryResponse(
        ok=case.is_ok,
        workspace_id="other" if case.is_foreign_workspace else "w1",
        session_id="other" if case.is_foreign_session else "child",
        total=case.total,
        returned=case.returned,
        entries=tuple(
            HistoryMessage(index=index, id=str(index), role="user", text="visible")
            for index in range(case.count)
        ),
    )
    is_valid = (
        case.is_ok
        and not case.is_foreign_workspace
        and not case.is_foreign_session
        and case.count == case.returned
        and case.count <= min(case.total, 250)
    )
    if is_valid:
        history_facts(frame, "w1", "child")
    else:
        with pytest.raises(ProtocolError):
            history_facts(frame, "w1", "child")


@given(text_bytes=st.integers(min_value=256 * 1024 - 2, max_value=256 * 1024 + 2))
def test_history_message_text_byte_bound(text_bytes: int) -> None:
    """A single visible message cannot exceed the UTF-8 byte limit."""
    frame = HistoryResponse(
        ok=True,
        workspace_id="w1",
        session_id="child",
        total=1,
        returned=1,
        entries=(HistoryMessage(0, "m", "user", "é" * (text_bytes // 2)),),
    )
    if len(frame.entries[0].text.encode()) <= 256 * 1024:
        history_facts(frame, "w1", "child")
    else:
        with pytest.raises(ProtocolError, match="Inconsistent"):
            history_facts(frame, "w1", "child")


@settings(max_examples=35, deadline=None)
@given(
    selections=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=12),
            st.integers(min_value=0, max_value=3),
        ),
        min_size=1,
        max_size=40,
    )
)
@pytest.mark.asyncio
async def test_history_cache_capacity_lru_and_expiry(
    selections: list[tuple[int, int]],
) -> None:
    """Generated selections evict the oldest used revision and expire on time."""
    reader = SessionHistoryReader(
        SessionReads(typ.cast("SessionQueries", mock.Mock(workspace_id="w1")), {})
    )
    expected: collections.OrderedDict[HistoryKey, None] = collections.OrderedDict()
    clock = 100.0
    with mock.patch.object(
        session_history, "time", types.SimpleNamespace(monotonic=lambda: clock)
    ):
        frame = ReadResult(ReadStatus.EMPTY, 1, SessionHistory("child", 0, ()))
        for session_number, revision in selections:
            key = HistoryKey(f"child-{session_number}", revision)
            touch_cache(reader, expected, key, frame)
            assert tuple(reader._recent) == tuple(expected), (
                "The worker must retain at most eight revisions in LRU order."
            )
            assert len(reader._recent) <= 8, (
                "History prose cannot exceed cache capacity."
            )
        clock += 16
        for timer in reader._expiry_timers.values():
            timer.cancel()
        for key, cached in tuple(reader._recent.items()):
            reader._expire(key, cached.expires_at)
        await asyncio.sleep(0)
        assert not reader._recent, "All cached prose must expire after fifteen seconds."
