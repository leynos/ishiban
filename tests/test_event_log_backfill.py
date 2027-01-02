"""A first index is quick, and the page says while it is incomplete (#196)."""

import typing as typ
from unittest import mock

import pytest
import sqlalchemy as sa
from falcon import testing
from storage_support import ingest_creations, opened_store

from ishiban.api import create_app
from ishiban.event_log import LogQuery
from ishiban.storage import event_log, event_log_reader

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_a_page_says_when_recent_events_are_missing(tmp_path: Path) -> None:
    """A long backfill differs from an empty journal and from a short delay."""
    with (
        mock.patch.object(event_log, "BATCH", 2),
        mock.patch.object(event_log_reader, "BATCH", 2),
    ):
        async with opened_store(tmp_path) as store:
            assert not await store.log.writer.collect_batch(), "Nothing to index."
            empty = await store.log.reader.page(LogQuery())
            assert not empty.is_indexing, "An empty journal is complete."
            await ingest_creations(store, await store.begin_generation(), 6)
            waiting = await store.log.reader.page(LogQuery())
            assert waiting.is_indexing, "Nothing is indexed yet."
            async with testing.ASGIConductor(create_app(store)) as client:
                answer = await client.get("/api/v1/event-log")
            assert answer.json["isIndexing"] is True, "Tell the browser as well."
            states = []
            while await store.log.writer.collect_batch():
                states.append((await store.log.reader.page(LogQuery())).is_indexing)
        async with opened_store(tmp_path) as reopened:
            page = await reopened.log.reader.page(LogQuery())
    assert states == [True, True, False], "Ignore a delay of one batch."
    assert [row.session_id for row in page.entries] == list("543210"), "Keep all."
    assert not page.is_indexing, "A stopped collector leaves a current index."


@pytest.mark.asyncio
async def test_only_the_index_commits_without_waiting_for_the_disk(
    tmp_path: Path,
) -> None:
    """The journal keeps full durability, because nothing can restore it."""
    async with opened_store(tmp_path) as store:
        modes = []
        for engine in (store.log.writer._journal, store.log.writer._index):
            async with engine.connect() as db:
                modes.append(await db.scalar(sa.text("PRAGMA synchronous")))
    assert modes == [2, 1], "Use FULL for the journal and NORMAL for the index."
