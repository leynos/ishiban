"""Exercise local chronology through the public ASGI and journal boundaries."""

import asyncio
import typing as typ
from pathlib import Path
from unittest import mock

import msgspec
import pytest
from falcon import testing
from hypothesis import given as generated
from hypothesis import strategies as st
from pytest_bdd import given, scenarios, then, when
from storage_support import EventOptions, envelope, ingest_creations, opened_store

from ishiban.api import create_app
from ishiban.collector_log import log_worker
from ishiban.domain import CatalogueEntry, ObservedSession
from ishiban.event_log import (
    Evidence,
    LatestTurn,
    LogEntry,
    LogQuery,
    Observation,
)

if typ.TYPE_CHECKING:
    from ishiban.storage import Store


async def _record(store: Store) -> None:
    """Commit all six event kinds with duplicate delivery and a metadata echo."""
    generation = await store.begin_generation()
    entry = CatalogueEntry(
        session_id="s1",
        machine_id="machine",
        title="Straße repair",
        archived=False,
        repo_full_name="org/project",
        branch_name="branch",
        pull_requests=[],
        stage="unclassified",
        stage_reason="",
        agent_config_id="provider-a",
        latest_user_msg_id="one",
    )
    await store.catalogue(entry, generation)
    start = envelope(
        1, options=EventOptions(event_type="turn.started", user_turn_id="one")
    )
    await store.ingest(start, generation)
    await store.ingest(start, generation)
    entry = msgspec.structs.replace(entry, latest_user_msg_id="two")
    await store.catalogue(entry, generation)
    finish = envelope(
        2,
        options=EventOptions(
            event_type="turn.finished", user_turn_id="one", outcome="failed"
        ),
    )
    finish.error = "Provider offline"
    await store.ingest(finish, generation)
    archived = msgspec.structs.replace(entry, archived=True)
    await store.catalogue(archived, generation)
    await store.catalogue(
        msgspec.structs.replace(archived, title="Renamed"), generation
    )


def _failure_row(entry: LogEntry) -> dict[str, object]:
    """Spell out the browser's row for the fixture's provider failure.

    Returns
    -------
    dict
        The JSON object for ``entry``.
    """
    return {
        "id": entry.id,
        "sessionId": "s1",
        "recorded": entry.recorded,
        "kind": "error",
        "title": "Straße repair",
        "detail": "Provider offline",
        "repository": "org/project",
        "config": "provider-a",
    }


@pytest.mark.asyncio
async def test_local_log(tmp_path: Path) -> None:
    """Searching after restart needs neither a collector nor a Lody response."""
    async with opened_store(tmp_path) as store:
        async with (
            opened_store(tmp_path) as cold_reader,
            testing.ASGIConductor(create_app(cold_reader)) as client,
        ):
            cold = await client.get("/api/v1/event-log")
            assert cold.headers["cache-control"] == "no-store", "Retry a cold index."
            assert cold.status_code == 503, "API reads must never launch backfill."
        await _record(store)
        snapshot = await store.snapshot()
        assert not await store.log.writer.collect_batch(), (
            "One batch covers the fixture."
        )
        page = await store.log.reader.page(LogQuery())
        entries = page.entries
        assert [row.kind for row in entries] == [
            "archive",
            "error",
            "turn-end",
            "steer",
            "send",
            "create",
        ], "Repeated delivery and metadata refresh must not invent transitions."
        assert not await store.log.writer.collect_batch(), "Resume from the checkpoint."
        assert await store.log.reader.page(LogQuery()) == page, (
            "Reopening preserves the page."
        )
        assert await store.snapshot() == snapshot, (
            "Indexing must leave the board alone."
        )
    async with (
        opened_store(tmp_path) as reader,
        testing.ASGIConductor(create_app(reader)) as client,
    ):
        url = "/api/v1/event-log"
        result = await client.get(
            url,
            params={
                "q": 'STRASSE "offline"',
                "repository": "org/project",
                "config": "provider-a",
            },
        )
        assert result.status_code == 200, "Read the published index."
        assert result.headers["cache-control"] == "no-store", "Never cache log rows."
        assert result.json["entries"] == [_failure_row(entries[1])], (
            "Combine all filters and keep the browser's field names."
        )
        first = (await client.get(url)).json
        assert set(first) == {
            "workspaceId",
            "indexedThrough",
            "entries",
            "next",
            "repositories",
            "configs",
        }, "The first page offers the filter choices."
        older = (await client.get(f"{url}?before={entries[0].id}")).json
        assert set(older) == {"workspaceId", "indexedThrough", "entries", "next"}, (
            "Later pages keep the browser's choices."
        )
        for query in ("config=b", "repository=b", "q=OR", "q=***"):
            empty = await client.get(f"{url}?{query}")
            assert not empty.json["entries"], "Filters must never broaden a search."
        for query in ("before=-1", "before=x"):
            invalid = await client.get(f"{url}?{query}")
            assert invalid.status_code == 400, "Malformed pages must fail closed."


@pytest.mark.parametrize("filter_name", ["repository", "config", "q"])
@pytest.mark.asyncio
async def test_oversized_filter_is_rejected(
    tmp_path: Path, *, filter_name: str
) -> None:
    """Reject every literal filter above its public length bound."""
    async with (
        opened_store(tmp_path) as store,
        testing.ASGIConductor(create_app(store)) as client,
    ):
        response = await client.get(
            "/api/v1/event-log", params={filter_name: "a" * 257}
        )
    assert response.status_code == 400, f"Reject an oversized {filter_name} filter."


@pytest.mark.parametrize(
    "raw", [b"\x00opaque", b'{"kind":"done"}', None], ids=["binary", "foreign", "own"]
)
@pytest.mark.asyncio
async def test_a_turn_needs_no_lody_evidence(tmp_path: Path, raw: bytes | None) -> None:
    """Any source's turn keeps its identity, outcome and error in the log."""
    async with opened_store(tmp_path) as store:
        journal = store.journal("local")
        generation = await journal.begin_generation()
        finish = EventOptions(
            event_type="turn.finished", user_turn_id="one", outcome="failed"
        )
        events = (
            envelope(1, options=EventOptions(session=ObservedSession("s1"))),
            envelope(
                2, options=EventOptions(event_type="turn.started", user_turn_id="one")
            ),
            envelope(3, options=finish),
        )
        events[2].error = "Provider offline"
        for event in events:
            await journal.ingest(event, generation, raw=raw)
        await store.log.writer.collect_batch()
        page = await store.log.reader.page(LogQuery())
    assert [row.detail for row in page.entries] == [
        "Provider offline",
        "failed · one",
        "Turn started · one",
        "First observed",
    ], "Read the facts that every source shares."


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["", "e" * 4097], ids=["absent", "oversized"])
async def test_bounded_failure_details(tmp_path: Path, error: str) -> None:
    """The index bounds text and identifies a failed turn without an error."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        session = ObservedSession("s1", title="A" * 513)
        await store.ingest(
            envelope(1, options=EventOptions(session=session)), generation
        )
        options = EventOptions(
            event_type="turn.finished", user_turn_id="t" * 257, outcome="failed"
        )
        event = envelope(2, options=options)
        event.error = error
        await store.ingest(event, generation)
        await store.log.writer.collect_batch()
        page = await store.log.reader.page(LogQuery())
    details = {row.kind: row.detail for row in page.entries}
    assert page.entries[-1].title == "A" * 512, "Bound the indexed title."
    assert details["turn-end"] == "failed · " + "t" * 256, "Bound the turn ID."
    expected = "e" * 4096 if error else "Failed turn · " + "t" * 256
    assert details["error"] == expected, "Bound the error or name the failed turn."


@pytest.mark.asyncio
async def test_first_page_filter_choices(tmp_path: Path) -> None:
    """Offer each non-empty choice once in sorted order."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        for index, suffix in enumerate(("z", "", "a", "z")):
            entry = CatalogueEntry(
                session_id=f"s{index}",
                machine_id="machine",
                title="Task",
                archived=False,
                repo_full_name=f"org/{suffix}" if suffix else "",
                branch_name=None,
                pull_requests=[],
                stage="unclassified",
                stage_reason="",
                agent_config_id=f"agent-{suffix}" if suffix else "",
            )
            await store.catalogue(entry, generation)
        await store.log.writer.collect_batch()
        async with testing.ASGIConductor(create_app(store)) as client:
            first = (await client.get("/api/v1/event-log")).json
    assert first["repositories"] == ["org/a", "org/z"], "Offer known repositories."
    assert first["configs"] == ["agent-a", "agent-z"], "Offer known configurations."


scenarios("features/event_log.feature")


async def _collect(directory: Path) -> None:
    """Observe a session population before any browser connects."""
    async with opened_store(Path(directory)) as store:
        generation = await store.begin_generation()
        await ingest_creations(store, generation, 81)
        complete = asyncio.Event()

        async def collect_batch() -> bool:
            """Signal completion after the real index transaction commits.

            Returns
            -------
            bool
                Whether to continue immediately.
            """
            pending = await store.log.writer.collect_batch()
            if not pending:
                complete.set()
            return pending

        async with (
            log_worker(mock.Mock(collect_batch=collect_batch)),
            asyncio.timeout(5),
        ):
            await complete.wait()


@given("the collector indexed many sessions while the browser was closed")
def collect_offline(tmp_path: Path) -> None:
    """Run the actual worker without an API process."""
    asyncio.run(_collect(tmp_path))


async def _pages(directory: Path) -> list[str]:
    """Follow an exclusive continuation after collector shutdown.

    Returns
    -------
    list
        Session IDs from consecutive response pages.
    """
    async with opened_store(directory) as reader:
        first = await reader.log.reader.page(LogQuery())
        cursor = first.next_before
        assert isinstance(cursor, int), "The first page needs a continuation."
        second = await reader.log.reader.page(LogQuery(before=cursor))
        assert second.next_before is None, "No continuation after the last page."
        return [row.session_id for page in (first, second) for row in page.entries]


@when("an operator reads two pages after the collector stops", target_fixture="ids")
def read_offline(tmp_path: Path) -> list[str]:
    """Open an independent reader.

    Returns
    -------
    list
        Ordered session identities.
    """
    return asyncio.run(_pages(tmp_path))


@then("the pages contain every session once in reverse observation order")
def verify_pages(ids: list[str]) -> None:
    """Check that pagination neither duplicates nor drops a creation."""
    assert ids == [str(i) for i in reversed(range(81))], "Keep commit order."


@generated(
    turn=st.text(max_size=32), message=st.text(max_size=32), archived=st.booleans()
)
def test_refresh_never_invents_input(
    *, turn: str, message: str, archived: bool
) -> None:
    """Reobserving the same catalogue evidence produces no more activity."""
    state = Evidence(archived=archived, message=message, running=turn)
    latest = LatestTurn(user_turn_id=turn, is_running=True)
    observation = Observation("catalogue", state, latest)
    assert not observation.changes(state), "Identical input is never a steer."
    delayed = Evidence(archived=archived, message=turn, running=turn)
    update = Observation("catalogue", delayed, latest)
    assert not update.changes(state), "A delayed turn ID is not a second input."
