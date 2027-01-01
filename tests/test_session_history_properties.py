"""Generated visible-history frames and cache transitions keep their bounds."""

import collections
import dataclasses as dc
import json

import msgspec
import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from session_history_support import FakeTime

from ishiban.history_cache import HistoryCache, HistoryKey
from ishiban.history_facts import (
    HistoryAuthor,
    HistoryMessage,
    SessionHistory,
    is_valid_history,
)
from ishiban.lody_history import HistoryResponse, history_facts
from ishiban.protocol import ProtocolError
from ishiban.session_read_results import ReadResult, ReadStatus


@dc.dataclass(frozen=True, slots=True)
class HistoryCase:
    """One generated combination of identity and visible-message counts."""

    count: int
    total: int | None
    returned: int
    has_more: bool | None
    is_ok: bool
    is_foreign_workspace: bool
    is_foreign_session: bool


def touch_cache(
    cache: HistoryCache,
    expected: collections.OrderedDict[HistoryKey, None],
    key: HistoryKey,
    frame: ReadResult[SessionHistory],
) -> None:
    """Apply one selection to both the worker cache and its LRU oracle."""
    if key in expected:
        assert cache.fresh(key) is frame, (
            "An unexpired selected revision must remain readable."
        )
        expected.move_to_end(key)
        return
    is_full = len(expected) == 8
    assert cache.remember(key, frame) == int(is_full), "Report each displaced reply."
    expected[key] = None
    if is_full:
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
        has_more=False,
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
        has_more=False,
        is_ok=True,
        is_foreign_workspace=False,
        is_foreign_session=False,
    )
)
@example(
    case=HistoryCase(
        count=2,
        total=1,
        returned=2,
        has_more=False,
        is_ok=True,
        is_foreign_workspace=False,
        is_foreign_session=False,
    )
)
@example(
    case=HistoryCase(
        count=2,
        total=2,
        returned=2,
        has_more=None,
        is_ok=True,
        is_foreign_workspace=False,
        is_foreign_session=False,
    )
)
@example(
    case=HistoryCase(
        count=2,
        total=None,
        returned=2,
        has_more=None,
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
        has_more=False,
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
        total=st.none() | st.integers(min_value=0, max_value=255),
        returned=st.integers(min_value=0, max_value=255),
        has_more=st.none() | st.booleans(),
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
        has_more=case.has_more,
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
        and case.count <= 250
        and (case.total is None or case.count <= case.total)
        and not (case.total is None and case.has_more is None)
    )
    if is_valid:
        facts = history_facts(frame, "w1", "child")
        assert facts.total == case.total, "Never invent a missing total."
        if case.has_more is not None:
            assert facts.has_more == case.has_more, "Trust the provider's report."
        else:
            assert facts.has_more == (case.total != case.count), (
                "Derive truncation from the total when it is the only evidence."
            )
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
def test_history_cache_capacity_lru_and_expiry(
    selections: list[tuple[int, int]],
) -> None:
    """Generated selections evict the oldest used revision and expire on time."""
    time_source = FakeTime()
    cache = HistoryCache(clock=lambda: time_source.now, schedule=time_source.schedule)
    expected: collections.OrderedDict[HistoryKey, None] = collections.OrderedDict()
    frame = ReadResult(ReadStatus.EMPTY, 1, SessionHistory("child", 0, ()))
    for session_number, revision in selections:
        key = HistoryKey(f"child-{session_number}", revision)
        touch_cache(cache, expected, key, frame)
        assert cache.keys() == tuple(expected), (
            "The worker must retain at most eight revisions in LRU order."
        )
        assert len(cache.keys()) <= 8, "History prose cannot exceed cache capacity."
    assert len(time_source.pending()) == len(cache.keys()), (
        "Displaced revisions must withdraw their timers."
    )
    time_source.now += 16
    time_source.fire()
    assert not cache.keys(), "All cached prose must expire after fifteen seconds."


@pytest.mark.parametrize("field", ["id", "name", "turn_id", "timestamp", "aggregate"])
def test_provider_history_byte_budget(field: str) -> None:
    """A provider cannot evade the reply bound through metadata or escaping."""
    huge = "x" * (4 * 1024 * 1024)
    entry = HistoryMessage(
        1,
        huge if field == "id" else "id",
        "user",
        "\x00" * (256 * 1024) if field == "aggregate" else "hello",
        huge if field == "timestamp" else None,
        HistoryAuthor(
            huge if field == "name" else None,
            huge if field == "turn_id" else None,
        ),
    )
    entries = (entry,) * (3 if field == "aggregate" else 1)
    assert not is_valid_history(SessionHistory("s", None, entries), "s"), (
        "Reject oversized provider history before caching."
    )


@pytest.mark.parametrize("extra", [0, 1])
def test_encoded_history_boundary(extra: int) -> None:
    """Accept a full multi-message budget and reject one additional byte."""
    entries = tuple(
        HistoryMessage(i, str(i), "user", "x" * (256 * 1024)) for i in range(15)
    )
    last = HistoryMessage(15, "15", "assistant", "")
    empty_tail = SessionHistory("s", 16, (*entries, last))
    limit = 4 * 1024 * 1024
    padding = limit - len(msgspec.json.encode(empty_tail)) + extra
    filled = msgspec.structs.replace(last, text="y" * padding)
    history = SessionHistory("s", 16, (*entries, filled))
    assert len(msgspec.json.encode(history)) == limit + extra, "Hit the wire boundary."
    assert is_valid_history(history, "s") is (extra == 0), "Use an inclusive limit."
