"""Check that retired owners stay visible without invoking a different CLI."""

import logging
import sqlite3
import typing as typ
from unittest import mock

import pytest
from batch_activity_support import seed_unknown_sessions
from falcon import testing
from sqlalchemy.exc import SQLAlchemyError
from storage_support import opened_store
from test_collector_enrichment_review import _family_catalogue
from test_collector_enrichment_unknown_fence import _older_activity

from ishiban import diagnostics
from ishiban.activity_enrichment import CollectorEnricher
from ishiban.api import create_app
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.lazy_activity import LazyActivity
from ishiban.session_agent import SessionAgentDetails
from ishiban.session_show import SessionShowReader
from ishiban.storage.enrichment_writer import (
    EnrichmentDeclined,
    enrich_unknown_activity,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_retired_projection_never_uses_default_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise read isolation after restarting without the original provider."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["shared"])
        before = await store.detail("shared")

    # Model a retained projection from an installation with a second writer.
    with sqlite3.connect(tmp_path / "ishiban.sqlite3") as connection:
        connection.execute(
            "UPDATE session_bindings SET provider_instance='retired' "
            "WHERE session_id='shared'"
        )
    lookup = mock.AsyncMock(return_value=None)
    for reader in (LazyActivity, SessionAgentDetails, SessionShowReader):
        monkeypatch.setattr(reader, "read", lookup)
    async with (
        opened_store(tmp_path) as store,
        testing.ASGIConductor(create_app(store)) as client,
    ):
        for resource in ("activity", "agent"):
            result = await client.simulate_get(f"/api/v1/sessions/shared/{resource}")
            assert result.status_code == 200, "A retired session remains known."
        response = await client.simulate_post(
            "/api/v1/sessions/recency", json={"sessionIds": ["shared"]}
        )
        assert response.status_code == 200, "A missing reader is a member outcome."
        assert await store.detail("shared") == before, (
            "History must survive retirement."
        )
    lookup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flight", [False, True])
async def test_retired_collector_keeps_history(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, *, in_flight: bool
) -> None:
    """Refuse both new reads and results already travelling when an owner retires."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["child"])
        with sqlite3.connect(tmp_path / "ishiban.sqlite3") as connection:
            connection.execute(
                "UPDATE session_bindings SET provider_instance='retired' "
                "WHERE session_id='child'"
            )
        generation = await store.begin_generation()
        before = await store.snapshot()
        if in_flight:
            result = await enrich_unknown_activity(
                store.enrichment, _older_activity(generation, 0)
            )
            assert result == EnrichmentDeclined("foreign_owner"), "Reject a late read."
        else:
            lookup = mock.AsyncMock(return_value=None)
            enricher = CollectorEnricher(store, "workspace")
            enricher.note_catalogue(_family_catalogue())
            with caplog.at_level(logging.INFO, logger="ishiban.activity_enrichment"):
                await enricher.enrich_once(
                    generation, readers=InjectedReaderPorts(lookup, lookup)
                )
            diagnostics.get_logger("root").flush_handlers()
            summaries = [
                message
                for message in caplog.messages
                if "category=foreign_owner" in message
            ]
            assert len(summaries) == 1, "Summarize refusals once per sweep."
            assert "foreign_owner_count=2" in summaries[0], "Count declined reads."
            assert "child" not in summaries[0], "Keep the session ID private."
            lookup.assert_not_awaited()
        assert await store.snapshot() == before, "Keep the projection and cursor."


@pytest.mark.asyncio
async def test_owner_query_failure_never_falls_back_to_cli(tmp_path: Path) -> None:
    """Keep a failed owner lookup local to the requested activity."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["shared"])
        with (
            mock.patch.object(
                type(store.registry), "owner", side_effect=SQLAlchemyError
            ),
            mock.patch.object(
                LazyActivity, "read", new_callable=mock.AsyncMock
            ) as read,
        ):
            async with testing.ASGIConductor(create_app(store)) as client:
                response = await client.simulate_get("/api/v1/sessions/shared/activity")
                assert response.status_code == 200, "Retain the known projection."
            read.assert_not_awaited()
