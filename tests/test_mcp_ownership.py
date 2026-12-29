"""Prove public identity routing over MCP with two owners of the same raw ID."""

import asyncio
import json
import typing as typ
from unittest import mock

import msgspec
import pytest
from batch_activity_support import seed_unknown_sessions
from session_history_support import revision_of, visible_history
from storage_support import EventOptions, envelope, opened_store
from test_board_queries import _PRIVATE_WORKSPACE, _configured, _family
from test_session_reads import _remote
from test_source_replay import _snapshot

from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.domain import AgentDetails, ObservedSession, SessionShowMetadata
from ishiban.lazy_activity import LazyActivity
from ishiban.lody_history import LodyHistoryReader
from ishiban.pull_request_details import PullRequestTitles, TitleRefresh
from ishiban.session_agent import SessionAgentDetails
from ishiban.session_reads import ReadCapabilities
from ishiban.session_show import SessionShowReader
from tests.loopback_support import served
from tests.mcp_support import client_at

if typ.TYPE_CHECKING:
    import pathlib

    from mcp import ClientSession


def _sources() -> ApiReaders:
    """Attach one peer while leaving a second peer retired.

    Returns
    -------
    ApiReaders
        Ports that answer only for the colliding upstream ID.
    """
    ports = ReadCapabilities(
        agent=mock.AsyncMock(return_value=AgentDetails(agent_type="peer")),
        activity=mock.AsyncMock(
            return_value=ObservedSession(
                "s1", state="idle", source="persisted", freshness="synced"
            )
        ),
        recency=mock.AsyncMock(
            return_value=SessionShowMetadata("s1", None, None, "2026-01-02T03:04:05Z")
        ),
        history=mock.AsyncMock(return_value=visible_history("s1", "Peer reply")),
    )
    return ApiReaders(providers={("local", "remote"): ports})


@pytest.mark.asyncio
async def test_colliding_owners(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retain a retired projection and successful siblings without fallback."""
    default = mock.AsyncMock(return_value=None)
    for reader in (
        LazyActivity,
        LodyHistoryReader,
        SessionAgentDetails,
        SessionShowReader,
    ):
        monkeypatch.setattr(reader, "read", default)
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
        active = await _remote(store, "local")
        retired = await _remote(store, "retired")
        cursor = await store.current_cursor()
        async with (
            served(create_app(store, sources=_sources()).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
        ):
            await _mixed_batches(client, active, retired)
            await _selected(client, active, await revision_of(store, active))
            rejected = await client.call_tool(
                "session_history",
                {
                    "workspaceId": "w1",
                    "sessionId": retired,
                    "revision": await revision_of(store, retired),
                },
            )
            assert rejected.isError, "Retired owner history must be rejected."
            assert await store.current_cursor() == cursor, (
                "On-demand session reads must not advance the journal cursor."
            )
        default.assert_not_awaited()


async def _mixed_batches(client: ClientSession, active: str, retired: str) -> None:
    """Keep the public distinction between availability and ownership."""
    ids = {"sessionIds": [active, retired]}
    activity = await client.call_tool("session_activity_batch", ids)
    assert activity.structuredContent, activity.content
    members = {
        m["sessionId"]: m["session"] for m in activity.structuredContent["results"]
    }
    assert members[active]["sessionId"] == active, (
        "Return activity for the selected active public identity."
    )
    assert members[retired] is None, "Do not fall back across a retired owner."
    recency = await client.call_tool("session_recency_batch", ids)
    assert recency.structuredContent, recency.content
    outcomes = {
        m["sessionId"]: m["outcome"] for m in recency.structuredContent["results"]
    }
    assert outcomes == {active: "available", retired: "unavailable"}, (
        "Preserve per-owner availability across the recency batch."
    )


async def _selected(client: ClientSession, public: str, revision: int) -> None:
    """Return peer evidence only at the selected revision."""
    scope = {"workspaceId": "w1", "sessionId": public}
    activity = await client.call_tool(
        "session_activity", {"sessionId": public, "includeKnown": True}
    )
    assert activity.structuredContent, activity.content
    assert activity.structuredContent["session"]["sessionId"] == public, (
        "Return activity under the public owner-qualified identity."
    )
    selected = {**scope, "lastEventId": revision}
    for operation in ("session_pull_requests", "refresh_session_pull_requests"):
        detail = await client.call_tool(operation, selected)
        assert detail.structuredContent, detail.content
        assert detail.structuredContent["sessionId"] == public, (
            "Keep pull-request details scoped to the selected public identity."
        )
        assert detail.structuredContent["lastEventId"] == revision, (
            "Echo the revision selected for pull-request details."
        )
    agent = await client.call_tool("session_agent", selected)
    assert agent.structuredContent, agent.content
    assert agent.structuredContent["agent"]["agentType"] == "peer", (
        "Read agent details from the selected peer owner."
    )
    history = await client.call_tool("session_history", {**scope, "revision": revision})
    assert history.structuredContent, history.content
    assert history.structuredContent["sessionId"] == public, (
        "Keep history bound to the selected public identity."
    )
    assert history.structuredContent["entries"][0]["text"] == "Peer reply", (
        "Return the selected peer's visible history."
    )
    assert "remote" not in json.dumps(history.structuredContent), (
        "Do not expose upstream owner identifiers in history results."
    )
    refreshed = await client.call_tool(
        "refresh_session_history", {**scope, "revision": revision, "search": "REPLY"}
    )
    assert refreshed.structuredContent == history.structuredContent, (
        "Refreshing history must preserve the same selected result."
    )
    stale = await client.call_tool(
        "session_history", {**scope, "revision": revision - 1}
    )
    assert stale.isError, "Reject history selected at an obsolete revision."


@pytest.mark.asyncio
async def test_rediscovered_history(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a previously cached conversation after removal and rediscovery."""
    lookup = mock.AsyncMock(return_value=visible_history("s1", "Before removal"))
    monkeypatch.setattr(LodyHistoryReader, "read", lookup)
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(_snapshot(1), generation)
        scope = {
            "workspaceId": "w1",
            "sessionId": "s1",
            "revision": await revision_of(store, "s1"),
        }
        async with (
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
        ):
            initial = await client.call_tool("session_history", scope)
            assert not initial.isError, initial.content
            await store.ingest(
                envelope(2, options=EventOptions(event_type="session.removed")),
                generation,
            )
            await store.ingest(_snapshot(3), generation)
            stale = await client.call_tool("session_history", scope)
            assert stale.isError, "Reject the removed session's cached revision."
            assert "Before removal" not in str(stale.content), (
                "Do not return cached conversation content after rediscovery."
            )
            lookup.assert_awaited_once()


@pytest.mark.asyncio
async def test_navigation_in_replay(tmp_path: pathlib.Path) -> None:
    """Retain public family links without exposing the upstream workspace."""
    async with opened_store(tmp_path) as store:
        public, parent, _ = await _family(store)
        async with (
            served(create_app(store, sources=_configured()).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
        ):
            snapshot = (await client.call_tool("board_snapshot", {})).structuredContent
            assert snapshot, "Return the replayed board snapshot."
            row = next(
                item for item in snapshot["sessions"] if item["sessionId"] == public
            )
            assert row["parentSessionId"] == parent, "Preserve public family links."
            assert row["navigation"]["workspace"] == "other-team", (
                "Retain the configured navigation destination."
            )
            changes = await client.call_tool(
                "board_changes",
                {
                    "workspaceId": "w1",
                    "after": row["lastEventId"] - 1,
                    "annotationRevision": 0,
                },
            )
            assert changes.structuredContent, "Return board changes after the cursor."
            assert changes.structuredContent["events"][0]["projection"] == row, (
                "Return the same family projection in the board change event."
            )
            export = await client.call_tool("dashboard_export", {})
            assert export.structuredContent, "Return the public dashboard export."
            public_results = msgspec.json.encode([
                snapshot,
                changes.structuredContent,
                export.structuredContent,
            ]).decode()
            assert _PRIVATE_WORKSPACE not in public_results, (
                "Keep the private workspace ID out of public dashboard results."
            )


@pytest.mark.asyncio
async def test_filter_provider_and_activity(tmp_path: pathlib.Path) -> None:
    """Search a peer family by its public ID without including the primary."""
    async with opened_store(tmp_path) as store:
        public, _, _ = await _family(store)
        async with (
            served(create_app(store, sources=_configured()).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
        ):
            result = await client.call_tool(
                "board_families", {"q": f" {public.upper()} "}
            )
            assert result.structuredContent, result.content
            (family,) = result.structuredContent["families"]
            assert family["activitySessionId"] == public, (
                "Search the family under its public activity identity."
            )
            provider = family["members"][0]["providerInstance"]
            matching = await client.call_tool(
                "board_families", {"provider": provider, "activity": family["activity"]}
            )
            assert matching.structuredContent == result.structuredContent, (
                "Provider and activity filters should retain the matching family."
            )
            hidden = await client.call_tool(
                "board_families", {"q": public, "provider": "lody-default"}
            )
            assert hidden.structuredContent, "Return an empty filtered family result."
            assert hidden.structuredContent["families"] == [], (
                "Exclude a family that does not match the selected provider."
            )


@pytest.mark.asyncio
async def test_batch_quota(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop starting refreshes after GitHub refuses the current batch."""
    refresh = mock.AsyncMock(
        side_effect=[
            TitleRefresh({}, is_partial=False),
            TitleRefresh({}, is_partial=True, failure="rate_limited"),
            TitleRefresh({}, is_partial=False),
        ]
    )
    monkeypatch.setattr(PullRequestTitles, "refresh", refresh)
    async with opened_store(tmp_path) as store:
        ids = ["s1", "s2", "s3"]
        await seed_unknown_sessions(store, ids)
        sessions = [
            {"sessionId": key, "lastEventId": await revision_of(store, key)}
            for key in ids
        ]
        async with (
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
        ):
            args = {"workspaceId": "w1", "sessions": sessions}
            cached = await client.call_tool("session_pull_requests_batch", args)
            assert cached.structuredContent, cached.content
            refresh.assert_not_awaited()
            result = await client.call_tool("refresh_session_pull_requests_batch", args)
            assert result.structuredContent, result.content
            first, refused, skipped = result.structuredContent["results"]
            assert not first["refresh"]["isPartial"], (
                "Keep the successful first refresh complete."
            )
            assert refused["refresh"]["failure"] == "rate_limited", (
                "Report the provider refusal on its own member."
            )
            assert refresh.await_count == 2, (
                "Stop starting refreshes after the provider refuses one."
            )
            assert skipped["status"] == 429, "Mark later work as rate limited."
            assert skipped["sessionId"] == "s3", "Identify the skipped batch member."
