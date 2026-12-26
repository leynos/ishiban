"""Check that retired owners stay visible without invoking a different CLI."""

import contextlib
import json
import logging
import sqlite3
import typing as typ
from unittest import mock

import pytest
from batch_activity_support import seed_unknown_sessions
from falcon import testing
from quiet_poll_support import enrich_unknown
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from storage_support import opened_store
from test_collector_enrichment_review import _family_catalogue
from test_collector_enrichment_unknown_fence import (
    _older_activity,
    _stale_recency_update,
)

from ishiban import diagnostics
from ishiban.activity_enrichment import CollectorEnricher
from ishiban.api import create_app
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.lazy_activity import LazyActivity
from ishiban.session_agent import SessionAgentDetails
from ishiban.session_show import SessionShowReader
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.storage.enrichment_writer import (
    EnrichmentDeclined,
    enrich_unknown_activity,
    record_session_recency,
)

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


def _retire_owner(tmp_path: Path, session_id: str) -> None:
    """Model an installation that retained data from a second provider."""
    with (
        contextlib.closing(sqlite3.connect(tmp_path / "ishiban.sqlite3")) as connection,
        connection,
    ):
        connection.execute(
            "UPDATE session_bindings SET provider_instance='retired' "
            "WHERE session_id=?",
            (session_id,),
        )


@pytest.fixture
def live_read(monkeypatch: pytest.MonkeyPatch) -> mock.AsyncMock:
    """Watch the three default readers for accidental fallback.

    Returns
    -------
    mock.AsyncMock
        A shared spy that records even an unsuccessful read.
    """
    lookup = mock.AsyncMock(return_value=None)
    for reader in (LazyActivity, SessionAgentDetails, SessionShowReader):
        monkeypatch.setattr(reader, "read", lookup)
    return lookup


async def _assert_unavailable(client: testing.ASGIConductor, store: Store) -> None:
    """Check the scoped nulls and member outcomes of a known, unreadable session."""
    projection = await store.session_projection("shared")
    assert projection is not None, "The retained session has a revision."
    identity = {"workspaceId": "w1", "sessionId": "shared"}
    activity = await client.simulate_get("/api/v1/sessions/shared/activity")
    assert activity.status_code == 200, "The session is still known."
    assert activity.json == {"workspaceId": "w1", "session": None}, (
        "A failed read cannot invent activity."
    )
    agent = await client.simulate_get("/api/v1/sessions/shared/agent")
    assert agent.status_code == 200, "The inspector retains the known identity."
    assert agent.json == {
        **identity,
        "agent": None,
        "outcome": "unavailable",
        "lastEventId": projection["lastEventId"],
    }, "Scope the unavailable agent to the retained revision."
    for resource, outcome in (
        ("activity", {"session": None}),
        ("recency", {"lastActivityEventId": 0, "outcome": "unavailable"}),
    ):
        response = await client.simulate_post(
            f"/api/v1/sessions/{resource}", json={"sessionIds": ["shared"]}
        )
        assert response.status_code == 200, "A reader failure is a member outcome."
        assert json.loads(response.content) == {**identity, **outcome}, (
            f"Preserve the scope and unavailable outcome for {resource}."
        )


@pytest.mark.asyncio
async def test_retired_projection_never_uses_default_reader(
    tmp_path: Path, live_read: mock.AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Exercise read isolation after restarting without the original provider."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["shared"])
        before = await store.detail("shared")

    _retire_owner(tmp_path, "shared")
    async with (
        opened_store(tmp_path) as store,
        testing.ASGIConductor(create_app(store)) as client,
    ):
        with caplog.at_level(logging.WARNING, logger="ishiban"):
            await _assert_unavailable(client, store)
        assert await store.detail("shared") == before, (
            "History must survive retirement."
        )
    live_read.assert_not_awaited()
    assert not caplog.records, "Retirement is an ordinary absence of a live reader."


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flight", [False, True])
async def test_retired_collector_keeps_history(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, *, in_flight: bool
) -> None:
    """Refuse both new reads and results already travelling when an owner retires."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["child"])
        _retire_owner(tmp_path, "child")
        generation = await store.begin_generation()
        before = await store.snapshot()
        if in_flight:
            result = await enrich_unknown_activity(
                store.enrichment, _older_activity(generation, 0)
            )
            assert result == EnrichmentDeclined("foreign_owner"), "Reject a late read."
            recency = await record_session_recency(
                store.enrichment, _stale_recency_update(generation, 0, None)
            )
            assert recency == EnrichmentDeclined("foreign_owner"), (
                "Reject history arriving after retirement."
            )
        else:
            lookup = mock.AsyncMock(return_value=None)
            enricher = CollectorEnricher(store, "workspace")
            enricher.replace_catalogue(_family_catalogue())
            with caplog.at_level(logging.INFO, logger="ishiban.activity_enrichment"):
                readers = InjectedReaderPorts(lookup, lookup)
                await enrich_unknown(enricher, generation, readers=readers)
                await enricher.enrich_once(generation, readers=readers)
            summaries = [
                message
                for message in caplog.messages
                if "category=foreign_owner" in message
            ]
            assert len(summaries) == 2, "Summarize refusals once per read pass."
            assert all("foreign_owner_count=1" in line for line in summaries), (
                "Count declined reads."
            )
            assert all("child" not in line for line in summaries), (
                "Keep the session ID private."
            )
            lookup.assert_not_awaited()
        assert await store.snapshot() == before, "Keep the projection and cursor."


@pytest.mark.asyncio
async def test_owner_query_failure_never_falls_back_to_cli(
    tmp_path: Path, live_read: mock.AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A database fault stays local to each member and emits one safe warning."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["shared"])
        with (
            contextlib.closing(
                sqlite3.connect(tmp_path / "ishiban.sqlite3")
            ) as connection,
            connection,
        ):
            connection.execute("ALTER TABLE session_bindings RENAME TO unavailable")
        async with testing.ASGIConductor(create_app(store)) as client:
            with caplog.at_level(logging.WARNING, logger="ishiban"):
                await _assert_unavailable(client, store)
    live_read.assert_not_awaited()
    expected = (
        "operation=session_binding.owner category=storage "
        f"error=OperationalError workspace_tag={diagnostics.identity_tag('w1')} "
        f"session_tag={diagnostics.identity_tag('shared')}"
    )
    assert caplog.messages == [expected] * 4, (
        "Log exactly one redacted warning per failed owner query."
    )
    assert all(
        record.name == "ishiban.session_reads"
        and record.levelno == logging.WARNING
        and record.exc_info is None
        for record in caplog.records
    ), "Keep SQL and identifiers out of tracebacks."


@pytest.mark.asyncio
async def test_failed_lookup_is_distinct_from_retirement(tmp_path: Path) -> None:
    """Even a non-operational registry failure is explicit at the storage boundary."""
    async with opened_store(tmp_path) as store:
        fault = SQLAlchemyError("private query")
        with (
            mock.patch.object(
                type(store.registry.engine), "connect", side_effect=fault
            ),
            pytest.raises(StorageUnavailableError) as raised,
        ):
            await store.registry.owner("shared")
        assert raised.value.__cause__ is fault, "Preserve the failure for the caller."


@pytest.mark.asyncio
async def test_recency_reader_failure_keeps_its_diagnostic(
    tmp_path: Path, live_read: mock.AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A fault after ownership resolution belongs to the recency reader."""
    fault = OperationalError("SELECT", {}, Exception("private"))
    live_read.configure_mock(side_effect=fault)
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["shared"])
        async with testing.ASGIConductor(create_app(store)) as client:
            response = await client.simulate_post(
                "/api/v1/sessions/recency", json={"sessionIds": ["shared"]}
            )
    live_read.assert_awaited_once()
    assert json.loads(response.content)["outcome"] == "unavailable", (
        "The member must report a failed history read."
    )
    assert caplog.messages == ["Session recency unavailable category=storage"], (
        "Do not misidentify a reader fault as an ownership outage."
    )
