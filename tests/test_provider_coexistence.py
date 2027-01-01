"""Carry pre-ownership SaaS sessions through an additive adoption and rollback.

The Lody adapter receives controlled CLI frames. The second source emits
application facts only. Neither source creates or mutates an upstream session.
"""

import asyncio
import json
import typing as typ
from contextlib import asynccontextmanager
from unittest import mock

import pytest
from bun_test_capture import capture_bun_test_output
from coexistence_support import (
    FIRST,
    PEER,
    REMOTE,
    SECOND,
    Peer,
    hosted_ports,
    hosted_progress,
)
from falcon import testing
from session_history_support import request_history, visible_history
from storage_support import as_snapshot, downgrade_database, opened_store
from test_board_queries import _replay
from test_collector_diagnostic_phase import _wait_for_health_state
from test_source_supervision import _wait

from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import AgentDetails, SessionShowMetadata
from ishiban.session_agent import SessionAgentDetails
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.source_supervision import AdditionalSource, SourceSupervision
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.storage import Store


@asynccontextmanager
async def supervised(
    store: Store,
    patch: pytest.MonkeyPatch,
    peer: Peer | None = None,
    *,
    returning: bool = False,
) -> cabc.AsyncIterator[None]:
    """Run and reap the collector before closing its backing store.

    Yields
    ------
    None
        An attached hosted source and any configured peer.
    """
    stdout = peer.stdout if peer else asyncio.StreamReader()
    options = CollectorOptions(
        github=False,
        source_ports=hosted_ports(patch, stdout, returning=returning),
        sleep=peer.pacing.sleep if peer else asyncio.sleep,
        supervision=SourceSupervision(
            additional_sources=(AdditionalSource(PEER, REMOTE, peer.ports),)
        )
        if peer
        else SourceSupervision(),
    )
    task = asyncio.create_task(
        Collector.primary(store, "hosted", options=options).run()
    )
    try:
        if peer:
            await _wait(store, "following", "following")
        else:
            await _wait_for_health_state(store, "following")
            await hosted_progress(store, 2)
        yield
    finally:
        await cancel_and_reap([task])
    assert task.cancelled(), "The collector must remain live until shutdown."
    if peer:
        assert peer.source.closed == peer.source.attempts, "Reap every peer attachment."
        await _wait(store, "stopped", "stopped")


async def _legacy_database(directory: Path, patch: pytest.MonkeyPatch) -> int:
    """Construct the pre-binding schema with A and B and one observed turn.

    Returns
    -------
    int
        Last durable workspace cursor before upgrade.
    """
    async with opened_store(directory) as store:
        async with supervised(store, patch):
            assert await _identities(store) == {"A": FIRST, "B": SECOND}, (
                "Seed hosted IDs."
            )
        cursor = await store.current_cursor()
    downgrade_database(directory / "ishiban.sqlite3", "0003_skipped_stream_events")
    return cursor


async def _identities(store: Store) -> dict[str, str]:
    """Read existing bindings without allocating missing ones.

    Returns
    -------
    dict[str, str]
        Stable public IDs indexed by workload letter.
    """
    result = {}
    for row in as_snapshot(await store.snapshot())["sessions"]:
        public = row["sessionId"]
        letter = row["title"].split()[1]
        is_peer = letter in {"C", "D"}
        owner = await store.registry.owner(public)
        expected = ExternalSessionRef(
            PEER if is_peer else LEGACY_PROVIDER,
            REMOTE if is_peer else "w1",
            {"A": FIRST, "B": SECOND, "C": FIRST, "D": SECOND, "E": "return"}[letter],
        )
        assert owner == expected, (
            "Retain each source, workspace and original session ID."
        )
        assert public not in result.values(), "Never collapse colliding source IDs."
        result[letter] = public
    return result


async def _inspect_reads(
    api: testing.ASGIConductor,
    store: Store,
    public: str,
    ports: dict[str, mock.AsyncMock],
) -> dict[str, object]:
    """Exercise the routed and unsupported reads on the mixed board.

    Returns
    -------
    dict[str, object]
        The hosted agent and the peer's translated history for the browser.
    """
    unsupported = await api.simulate_get(
        "/api/v1/session-agent", params={"sessionId": public}
    )
    assert unsupported.json["outcome"] == "unsupported", (
        "Never substitute a hosted reader."
    )
    response = await api.simulate_post(
        "/api/v1/sessions/recency", json={"sessionIds": [public]}
    )
    assert json.loads(response.content)["sessionId"] == public, "Return the public ID."
    ports["recency"].assert_awaited_once_with(FIRST, mock.ANY)
    agent = await api.simulate_get("/api/v1/session-agent", params={"sessionId": FIRST})
    ports["hosted"].assert_awaited_once_with(FIRST, mock.ANY)
    assert agent.json["outcome"] == "available", "Capture a valid hosted label."
    messages = await request_history(api, store, public)
    assert messages.status_code == 200, "Read the peer's own conversation."
    ports["history"].assert_awaited_once_with(FIRST, mock.ANY)
    return {"agent": agent.json, "history": messages.json}


async def _mixed_api(
    store: Store, patch: pytest.MonkeyPatch
) -> tuple[dict[str, object], dict[str, str]]:
    """Capture real Falcon snapshots and SSE across an isolated outage.

    Returns
    -------
    tuple[dict[str, object], dict[str, str]]
        Replay evidence and the four public IDs across both sources.
    """
    peer = Peer()
    ports = {
        "hosted": mock.AsyncMock(return_value=AgentDetails("hosted-agent")),
        "recency": mock.AsyncMock(
            return_value=SessionShowMetadata(FIRST, None, None, None)
        ),
        "history": mock.AsyncMock(return_value=visible_history(FIRST, "Peer reply")),
    }
    patch.setattr(SessionAgentDetails, "read", ports["hosted"])
    capabilities = ReadCapabilities(recency=ports["recency"], history=ports["history"])
    sources = ApiReaders(providers={(PEER, REMOTE): capabilities})
    async with (
        testing.ASGIConductor(create_app(store, sources=sources)) as api,
        supervised(store, patch, peer),
    ):
        assert peer.source.positions == [None], (
            "A hosted position cannot resume the peer."
        )
        await peer.send(2, "turn")
        assert await store.journal(LEGACY_PROVIDER).checkpoint("stream") == 2, (
            "Preserve hosted progress."
        )
        assert peer.source.checkpoint, "Install the provider checkpoint."
        assert await peer.source.checkpoint("stream") == 2, (
            "Keep separate matching positions."
        )
        ids = await _identities(store)
        assert set(ids) == set("ABCD"), "Adopt both new sessions."
        snapshot = (await api.simulate_get("/api/v1/snapshot")).json
        reads = await _inspect_reads(api, store, ids["C"], ports)
        health = await peer.recover(store)
        assert health["generation"] == 2, "Restart only the peer."
        assert "incomplete" in str(health["lastError"]), "Process the partial page."
        assert peer.source.positions == [None, 2], (
            "Resume from the peer's own checkpoint."
        )
        assert await _identities(store) == ids, "Retain D across partial discovery."
        cursor = snapshot["cursor"]
        events = await asyncio.wait_for(
            _replay(store, cursor, sources, count=len(await store.events(cursor))),
            timeout=5,
        )
        return {
            "initial": snapshot,
            "events": events,
            **reads,
            "recovered": (await api.simulate_get("/api/v1/snapshot")).json,
        }, ids


async def _rollback(
    directory: Path, patch: pytest.MonkeyPatch, ids: dict[str, str]
) -> dict[str, object]:
    """Replay on restart and resume hosted discovery before retiring the peer.

    Returns
    -------
    dict[str, object]
        The new API snapshot after removing the secondary capabilities.
    """
    async with opened_store(directory) as store:
        assert await _identities(store) == ids, "Restore both providers after restart."
        peer = Peer()
        async with supervised(store, patch, peer, returning=True):
            assert peer.source.positions == [3], (
                "Restart at the committed peer position."
            )
            assert await _identities(store) == {**ids, "E": "return"}, "Only E is new."
            before = await store.snapshot()
            await peer.send(2, "turn")
            assert await store.snapshot() == before, (
                "Duplicate replay must not append or change projections."
            )
            await peer.send(4, "after-return")
            assert peer.source.checkpoint, "Restore the peer checkpoint reader."
            assert await peer.source.checkpoint("stream") == 4, (
                "Keep the peer attached."
            )
            assert await store.journal(LEGACY_PROVIDER).checkpoint("stream") == 3, (
                "Keep hosted progress separate."
            )
        async with testing.ASGIConductor(create_app(store)) as api:
            for letter in ("C", "D"):
                detail = await api.simulate_get(
                    "/api/v1/session-detail", params={"sessionId": ids[letter]}
                )
                assert detail.json["session"]["supportedActions"] == [], (
                    "Retain readable history without routing."
                )
            return (await api.simulate_get("/api/v1/snapshot")).json


@pytest.mark.asyncio
async def test_migrate_coexist_restart_and_resume_hosted_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Carry external observations through migration, API and browser."""
    cursor = await _legacy_database(tmp_path, monkeypatch)
    async with opened_store(tmp_path) as store:
        assert await store.current_cursor() == cursor, (
            "Do not renumber the legacy journal."
        )
        assert await _identities(store) == {"A": FIRST, "B": SECOND}, "Keep hosted IDs."
        capture, ids = await _mixed_api(store, monkeypatch)
    capture["rollback"] = await _rollback(tmp_path, monkeypatch, ids)
    evidence = tmp_path / "coexistence.json"
    evidence.write_text(json.dumps(capture), encoding="utf-8")
    monkeypatch.setenv("ISHIBAN_COEXISTENCE", str(evidence))
    result = await capture_bun_test_output(
        tmp_path,
        test_file="tests/provider-coexistence.test.tsx",
        variable="ISHIBAN_COEXISTENCE_RESULT",
    )
    assert json.loads(result) == sorted([*ids.values(), "return"]), (
        "Render every public ID."
    )
