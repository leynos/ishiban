"""Generate event log inputs for quoting, offsets, paging and transitions.

This module exercises the domain and the tokenizer without HTTP. The paging and
batch properties use the real sidecar with small page and batch sizes.
"""

import asyncio
import itertools
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from storage_support import EventOptions, envelope, ingest_creations, opened_store

from ishiban.domain import ObservedSession
from ishiban.event_log import Evidence, LatestTurn, LogKind, LogQuery, Observation
from ishiban.log_wording import describe
from ishiban.storage import event_log as writer_module
from ishiban.storage.event_log_reader import LogReader
from ishiban.storage.log_search import WORDS_TABLE, Words, document, expression

_QUOTED_TERMS = re.compile(r'"[^"\s]*"( "[^"\s]*")*')
_HOSTILE = ["a OR b", 'x" NEAR("y', "col:* -z ^", "Straße İ", "***", ""]
_NAMES = st.sampled_from(["", "one", "two", "three"])


@settings(deadline=None)
@given(st.one_of(st.text(), st.sampled_from(_HOSTILE)))
def test_search_text_is_only_ever_quoted_terms(text: str) -> None:
    """No input reaches FTS5 as syntax, and a document matches its own words."""
    query = expression(text)
    assert _QUOTED_TERMS.fullmatch(query), "Every term is a quoted literal."
    index = sqlite3.connect(":memory:")
    index.execute(WORDS_TABLE)
    index.execute("INSERT INTO words(body) VALUES (?)", (document(text),))
    found = index.execute("SELECT 1 FROM words WHERE words MATCH ?", (query,))
    assert bool(found.fetchall()) == (query != '""'), "Match exactly its own terms."
    index.close()


def test_every_word_character_can_be_searched() -> None:
    """SQLite's own Unicode tables must not discard a character ``Words`` keeps.

    By default FTS5 drops 21 letters, such as U+19B0, that later versions of
    Unicode moved out of the combining marks.
    """
    kept = [c for c in map(chr, range(sys.maxunicode + 1)) if document(c)]
    index = sqlite3.connect(":memory:")
    index.execute(WORDS_TABLE)
    rows = [(ord(c), document(c)) for c in kept]
    index.executemany("INSERT INTO words(rowid,body) VALUES (?,?)", rows)
    match = "SELECT 1 FROM words WHERE words MATCH ? AND rowid=?"
    lost = [
        f"U+{ord(c):04X}"
        for c in kept
        if not index.execute(match, (expression(c), ord(c))).fetchone()
    ]
    index.close()
    assert {"a", "\u0529", "\u19b0"} <= set(kept), "Cover old and newer letters."
    assert not lost, "Find each character by itself."


@settings(deadline=None)
@given(st.text())
@example("Straße repair — 🜁 nicode_İ")
def test_token_spans_are_utf8_byte_offsets(text: str) -> None:
    """Each span slices the encoded original back to its folded token."""
    raw = text.encode()
    end = 0
    for word, start, stop in Words().tokenize(text):
        assert end <= start < stop <= len(raw), "Spans are ordered and in range."
        assert raw[start:stop].decode().casefold() == word, "Spans name their token."
        end = stop
    folded = [word for word, _, _ in Words().tokenize(text)]
    assert folded == document(text).split(), "The document keeps every token."


async def _follow(reader: LogReader) -> list[list[str]]:
    """Follow every continuation from the newest page.

    Returns
    -------
    list
        Session IDs, page by page.
    """
    pages, before = [], None
    while True:
        page = await reader.page(LogQuery(before=before))
        pages.append([entry.session_id for entry in page.entries])
        before = page.next_before
        if before is None:
            return pages


async def _walk(directory: Path, sessions: int, size: int) -> list[list[str]]:
    """Index one creation per session, then follow every continuation.

    Returns
    -------
    list
        Session IDs, page by page.
    """
    async with opened_store(directory) as store:
        generation = await store.begin_generation()
        await ingest_creations(store, generation, sessions)
        while await store.log.writer.collect_batch():
            pass
        reader = LogReader(
            store.log.reader._index,
            store.workspace_id,
            journal=store.log.writer._journal,
            page_size=size,
        )
        return await _follow(reader)


@settings(max_examples=15, deadline=None)
@given(sessions=st.integers(0, 25), size=st.integers(1, 9))
@example(sessions=18, size=9)
def test_paging_returns_every_entry_once(*, sessions: int, size: int) -> None:
    """Continuations neither drop nor repeat rows, and end only at the end."""
    with tempfile.TemporaryDirectory() as directory:
        pages = asyncio.run(_walk(Path(directory), sessions, size))
    seen = list(itertools.chain.from_iterable(pages))
    assert seen == [str(number) for number in reversed(range(sessions))], "Keep order."
    assert all(len(page) == size for page in pages[:-1]), "Only the last is short."
    assert pages[-1] or sessions == 0, "Offer no continuation to an empty page."


@pytest.mark.parametrize(
    ("sessions", "batches", "pages"),
    # Opening the generation adds one journal row to those of the sessions.
    [
        pytest.param(255, [False], [80, 80, 80, 15], id="one-full-batch"),
        pytest.param(256, [True, False], [80, 80, 80, 16], id="one-over"),
    ],
)
def test_full_batches_and_pages_keep_every_entry(
    tmp_path: Path, sessions: int, batches: list[bool], pages: list[int]
) -> None:
    """Default pages lose nothing at the edge of a full batch of 256 rows."""

    async def read() -> tuple[list[bool], list[list[str]]]:
        """Index in smaller batches than usual, then read default pages.

        Returns
        -------
        tuple
            Whether each batch left more work, and session IDs by page.
        """
        async with opened_store(tmp_path) as store:
            generation = await store.begin_generation()
            await ingest_creations(store, generation, sessions)
            with mock.patch.object(writer_module, "BATCH", 256):
                pending = [await store.log.writer.collect_batch()]
                while pending[-1]:
                    pending.append(await store.log.writer.collect_batch())
            return pending, await _follow(store.log.reader)

    pending, found = asyncio.run(read())
    assert pending == batches, "Only a longer backlog needs another batch."
    assert [len(page) for page in found] == pages, "Fill each page but the last."
    seen = list(itertools.chain.from_iterable(found))
    assert seen == [str(number) for number in reversed(range(sessions))], "Keep order."


def _turn(user_turn_id: str, state: str, error: str) -> LatestTurn:
    """Translate a generated turn state into the domain's facts.

    Returns
    -------
    LatestTurn
        The turn as an adapter would report it.
    """
    return LatestTurn(
        user_turn_id=user_turn_id,
        is_running=state == "running",
        has_failed=state == "failed",
        outcome=state,
        error=error,
    )


_STEPS = st.tuples(
    st.sampled_from(["catalogue", "turn-started", "turn-finished"]),
    st.builds(_turn, _NAMES, st.sampled_from(["running", "done", "failed"]), _NAMES),
    st.booleans(),
    _NAMES,
)


def _is_steer(previous: Evidence, now: Evidence) -> bool:
    """State when a refreshed catalogue shows new input to a running turn.

    Returns
    -------
    bool
        Whether the same turn runs on with another message.
    """
    has_input = bool(now.running and previous.message and now.message)
    is_same_turn = now.running == previous.running
    return (
        has_input
        and is_same_turn
        and now.message not in {previous.message, now.running}
    )


def _expected(
    previous: Evidence | None, observation: Observation
) -> dict[LogKind, bool]:
    """State each edge without the classifier's own code.

    Returns
    -------
    dict
        Every kind, and whether this observation must report it.
    """
    now, turn = observation.evidence, observation.turn
    prior = previous or Evidence()
    is_refresh = observation.occurrence == "catalogue"
    has_finished = observation.occurrence == "turn-finished"
    return {
        "create": previous is None,
        "archive": now.archived and not prior.archived,
        "steer": is_refresh and _is_steer(prior, now),
        "send": observation.occurrence == "turn-started",
        "turn-end": has_finished,
        "error": has_finished and bool(turn.has_failed or turn.error),
    }


@settings(deadline=None)
@given(st.lists(_STEPS, max_size=20))
@example(
    steps=[
        ("turn-started", _turn("one", "running", ""), False, "two"),
        ("catalogue", _turn("two", "running", ""), False, "three"),
    ]
)
def test_transitions_hold_over_any_history(steps: list[tuple]) -> None:
    """Creation, archive, steering and failure follow only their own edges."""
    previous: Evidence | None = None
    for occurrence, turn, archived, message in steps:
        observation = Observation.of(
            occurrence, turn, archived=archived, message=message
        )
        running = turn.user_turn_id if turn.is_running else ""
        assert observation.evidence == Evidence(archived, message, running), (
            "Remember the message, the archive and only a running turn."
        )
        kinds = [change.kind for change in observation.changes(previous)]
        expected = _expected(previous, observation)
        assert sorted(kinds) == sorted(k for k, holds in expected.items() if holds), (
            "Report each edge once, and no other."
        )
        previous = observation.evidence


@pytest.mark.parametrize("name", ["t1", "t" * 257])
def test_steering_reports_the_running_turn(name: str) -> None:
    """A new message is worded with its turn, bounded as every other entry is."""
    turn = _turn(name, "running", "")
    first = Observation.of("turn-started", turn, archived=False, message="m1")
    later = Observation.of("catalogue", turn, archived=False, message="m2")
    assert [describe(change) for change in later.changes(first.evidence)] == [
        f"New input during turn · {name[:256]}"
    ], "Name the steered turn."
    assert later.evidence.running == name, "Compare turns by their whole identity."


async def _replay(
    directory: Path, deliveries: list[tuple[int, bool]], size: int
) -> tuple[list[int], list[str]]:
    """Ingest with repeated delivery, indexing with a new writer each batch.

    Returns
    -------
    tuple
        The checkpoint after each batch, and the logged session IDs.
    """
    async with opened_store(directory) as store:
        generation = await store.begin_generation()
        for number, (session, is_repeated) in enumerate(deliveries):
            observed = ObservedSession(session_id=str(session), title="Example")
            event = envelope(number + 1, options=EventOptions(session=observed))
            event.session_id = observed.session_id
            for _ in range(1 + is_repeated):
                await store.ingest(event, generation)
    checkpoints: list[int] = []
    pending = True
    while pending:
        async with opened_store(directory) as store:
            with mock.patch.object(writer_module, "BATCH", size):
                pending = await store.log.writer.collect_batch()
            checkpoints.append(store.log.writer.indexed_through or 0)
            page = await store.log.reader.page(LogQuery())
    return checkpoints, [entry.session_id for entry in page.entries]


@settings(max_examples=15, deadline=None)
@given(
    st.lists(st.tuples(st.integers(0, 6), st.booleans()), max_size=12),
    st.integers(1, 4),
)
@example(deliveries=[(0, True), (1, False), (0, False), (2, True)], size=2)
def test_batches_and_restarts_log_each_session_once(
    deliveries: list[tuple[int, bool]], size: int
) -> None:
    """No batch boundary, restart or duplicate drops or repeats a creation."""
    with tempfile.TemporaryDirectory() as directory:
        checkpoints, logged = asyncio.run(_replay(Path(directory), deliveries, size))
    assert checkpoints == sorted(checkpoints), "The checkpoint never regresses."
    first_seen = list(dict.fromkeys(str(session) for session, _ in deliveries))
    assert logged == first_seen[::-1], "Log each session once, in observed order."
