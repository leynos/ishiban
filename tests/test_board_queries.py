"""Exercise public identity, navigation and health across Falcon and replay."""

import contextlib as ctx
import json
import typing as typ
from unittest import mock

import msgspec
import pytest
from diagnostic_assertions import assert_warning_contract
from falcon import testing
from sqlalchemy.exc import OperationalError
from storage_support import EventOptions, envelope, observed_session, opened_store
from test_source_replay import _snapshot
from test_storage_catalogue import entry

from ishiban.api import EventsResource, create_app
from ishiban.api_readers import ApiReaders
from ishiban.board_queries import BoardQueries, View, board_health
from ishiban.diagnostics import identity_tag
from ishiban.public_projection import public_provider_name
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import (
    LEGACY_PROVIDER,
    ExternalSessionRef,
    SessionRegistry,
)
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store

_PRIVATE_WORKSPACE = "unix:///private/agent.sock"
_SOURCE = "peer"


async def _family(store: Store) -> tuple[str, str, int]:
    """Publish identical external families on two providers.

    Returns
    -------
    tuple
        Public peer child, public peer parent and peer generation.
    """
    primary = await store.begin_generation()
    await store.catalogue(entry(parent_session_id="root"), primary)
    await store.health("following", primary)
    peer = store.journal(_SOURCE, upstream_workspace=_PRIVATE_WORKSPACE)
    generation = await peer.begin_generation()
    ids = await store.registry.bind(
        ExternalSessionRef(_SOURCE, _PRIVATE_WORKSPACE, "s1"),
        parent_external_id="root",
    )
    assert ids.parent_session_id, "Reserve the peer parent before discovery."
    await peer.catalogue(
        msgspec.structs.replace(
            entry(parent_session_id=ids.parent_session_id), session_id=ids.session_id
        ),
        generation,
    )
    await peer.health("following", generation)
    return ids.session_id, ids.parent_session_id, generation


def _configured() -> ApiReaders:
    """Return explicitly public navigation and a single optional operation.

    Returns
    -------
    ApiReaders
        A peer that exposes recency without agent or activity support.
    """
    return ApiReaders(
        workspace_slug="main-team",
        providers={
            (_SOURCE, _PRIVATE_WORKSPACE): ReadCapabilities(
                recency=mock.AsyncMock(), public_lody_slug="other-team"
            )
        },
    )


async def _replay(
    store: Store, after: int, sources: ApiReaders, count: int = 1
) -> list[View]:
    """Read exactly the requested number of ordered public SSE projections.

    Returns
    -------
    list[View]
        For example, the three phases during a peer reconnect.
    """
    board = BoardQueries(store.workspace_id, store.registry, sources)
    async with ctx.aclosing(EventsResource(store, board=board).tail(after)) as stream:
        return [typ.cast("View", (await anext(stream)).json) for _ in range(count)]


@pytest.mark.asyncio
async def test_public_family_uses_only_its_original_owner(tmp_path: Path) -> None:
    """Snapshot, detail and replay agree on the public key and destination."""
    async with opened_store(tmp_path) as store:
        public, parent, _ = await _family(store)
        sources = _configured()
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            response = await api.simulate_get("/api/v1/snapshot")
            detail = await api.simulate_get(
                "/api/v1/session-detail", params={"sessionId": public}
            )
            agent = await api.simulate_get(
                "/api/v1/session-agent", params={"sessionId": public}
            )
            sessions = {row["sessionId"]: row for row in response.json["sessions"]}
            child = sessions[public]
            replay = (await _replay(store, child["lastEventId"] - 1, sources))[0]
    assert replay["sessionId"] == public, (
        "SSE envelope must address the public session."
    )
    assert replay["projection"] == detail.json["session"] == child, (
        "Use one board model."
    )
    assert child["parentSessionId"] == parent != "root", "Isolate the two families."
    assert child["providerInstance"] == public_provider_name(_SOURCE), (
        "Publish the owner alias."
    )
    assert child["supportedActions"] == ["recency", "open"], (
        "Do not infer agent support."
    )
    assert agent.json["outcome"] == "unsupported", "Do not fall through to Lody."
    assert agent.json["lastEventId"] == child["lastEventId"], "Scope late responses."
    assert child["navigation"] == {
        "kind": "lody-web",
        "workspace": "other-team",
        "externalId": "s1",
    }, "Use the remote key for navigation only."
    assert sessions["s1"]["providerInstance"] == LEGACY_PROVIDER, (
        "Identify old sessions."
    )
    assert sessions["s1"]["navigation"]["workspace"] == "main-team", (
        "Preserve the slug."
    )
    assert _PRIVATE_WORKSPACE not in json.dumps(response.json), (
        "Keep connection details private."
    )


@pytest.mark.asyncio
async def test_outage_and_reconnect_are_immutable_health_events(tmp_path: Path) -> None:
    """A refused peer changes aggregate health without rewriting either stage."""
    async with opened_store(tmp_path) as store:
        public, _, generation = await _family(store)
        peer = store.journal(_SOURCE, upstream_workspace=_PRIVATE_WORKSPACE)
        async with testing.ASGIConductor(create_app(store)) as api:
            before = (await api.simulate_get("/api/v1/snapshot")).json
            await peer.health("disconnected", generation, _PRIVATE_WORKSPACE)
            failed = (await api.simulate_get("/api/v1/snapshot")).json
            await peer.health("following", await peer.begin_generation())
            after = (await api.simulate_get("/api/v1/snapshot")).json
            events = await _replay(store, before["cursor"], ApiReaders(), 3)
    assert before["sessions"] == failed["sessions"] == after["sessions"], (
        "Retain all evidence."
    )
    assert before["collector"]["aggregateState"] == "healthy", "Both sources follow."
    health = failed["collector"]
    assert events[0]["projection"] == health, (
        "Replay must retain the historical outage."
    )
    assert health["aggregateState"] == "degraded", "Expose partial service."
    assert health["connectivity"] == "online", "The primary remains unaffected."
    assert health["sources"][0]["connectivity"] == "offline", (
        "Identify the offline peer."
    )
    assert events[-1]["projection"] == after["collector"], "Reconnection must converge."
    assert events[-1]["cursor"] == after["cursor"], "Keep one workspace cursor."
    assert _PRIVATE_WORKSPACE not in json.dumps(events), "Hide private diagnostics."
    child = next(row for row in after["sessions"] if row["sessionId"] == public)
    assert child["navigation"] is None, "Do not invent a Lody route."
    assert child["supportedActions"] == [], "Missing ports disable provider actions."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instance",
    ["unix:///private/observer.sock", "worker-host", "runner123", "node.lan"],
)
async def test_observation_replays_source_receipt_without_leaking_address(
    tmp_path: Path,
    instance: str,
) -> None:
    """Untrusted upstream settings cannot supply links or public provider labels."""
    sources = ApiReaders(
        providers={
            (instance, "w1"): ReadCapabilities(public_lody_slug="javascript:alert(1)")
        }
    )
    async with opened_store(tmp_path) as store:
        peer = store.journal(instance)
        generation = await peer.begin_generation()
        await peer.health("following", generation)
        cursor = await peer.ingest(_snapshot(1), generation)
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            snapshot = (await api.simulate_get("/api/v1/snapshot")).json
            event = (await _replay(store, cursor - 1, sources))[0]
            dump = (await api.simulate_get("/.json")).json
            detail = (
                await api.simulate_get(
                    "/api/v1/session-detail", params={"sessionId": event["sessionId"]}
                )
            ).json
    session = snapshot["sessions"][0]
    peer_health = snapshot["collector"]["sources"][0]
    assert session["navigation"] is None, "An unsafe slug cannot become a route."
    assert session["providerInstance"] == peer_health["providerInstance"], (
        "Use one stable alias."
    )
    assert event["projection"] == session, "Replay must use the same owner."
    assert event["receivedAt"] == peer_health["lastReceivedAt"], "Replay the receipt."
    assert peer_health["sourceFreshness"] == "current", "Show recent evidence."
    assert dump["tasks"][0]["lodyUrl"] is None, "Do not fall back to the primary."
    assert instance not in json.dumps([snapshot, event, dump, detail]), (
        "Keep addresses private."
    )


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("connecting", "connecting"),
        ("disconnected", "offline"),
        ("following", "healthy"),
    ],
)
def test_legacy_phase_defaults(state: str, expected: str) -> None:
    """A legacy observer works without an additional source array."""
    health = board_health({
        "generation": 1,
        "state": state,
        "lastError": None,
        "lastReceivedAt": None,
    })
    assert health["aggregateState"] == expected, "Use the sole observer."
    assert health["sourceFreshness"] == "unknown", "Never invent a receipt."
    assert "sources" not in health, "Keep secondary records optional."


@pytest.mark.asyncio
async def test_export_resolves_peer_family_without_public_ids_in_url(
    tmp_path: Path,
) -> None:
    """A late peer root enables a web route using both original external IDs."""
    async with opened_store(tmp_path) as store:
        public, parent, generation = await _family(store)
        peer = store.journal(_SOURCE, upstream_workspace=_PRIVATE_WORKSPACE)
        await peer.catalogue(
            msgspec.structs.replace(entry(), session_id=parent), generation
        )
        update = envelope(1, options=EventOptions(session=observed_session()))
        await peer.ingest(
            msgspec.structs.replace(update, workspace_id=_PRIVATE_WORKSPACE), generation
        )
        async with testing.ASGIConductor(
            create_app(store, sources=_configured())
        ) as api:
            snapshot = (await api.simulate_get("/api/v1/snapshot")).json
            dump = (await api.simulate_get("/.json")).json
    task = next(row for row in dump["tasks"] if row["taskId"] == parent)
    child = next(row for row in snapshot["sessions"] if row["sessionId"] == public)
    assert task["activitySessionId"] == public, "Keep the selected public tab."
    for field in ("providerInstance", "navigation", "supportedActions"):
        assert task[field] == child[field], (
            "Use the same activity identity as the browser."
        )
    assert (
        task["lodyUrl"] == "https://lody.ai/other-team/sessions/root?tab=session%3As1"
    ), "Use external keys only."
    assert dump["collector"] == snapshot["collector"], "Publish the same health."


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [LEGACY_PROVIDER, "peer"])
async def test_skipped_metadata_advances_only_the_source_checkpoint(
    tmp_path: Path, provider: str
) -> None:
    """A quiet skip must leave the published receipt reproducible from SSE."""
    received = "2026-01-01T12:00:00.000+00:00"
    async with opened_store(tmp_path) as store:
        journal = store.journal(provider)
        generation = await journal.begin_generation()
        with mock.patch(
            "ishiban.storage.session_events.utc_timestamp", return_value=received
        ):
            cursor = await journal.ingest(_snapshot(1), generation)
        assert await journal.ingest(_snapshot(2), generation) == cursor, (
            "Identical metadata must not emit a second board event."
        )
        assert await journal.checkpoint("stream-1") == 2, "Resume past the skip."
        assert await store.current_cursor() == cursor, "Preserve journal order."
        sources = ApiReaders()
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            snapshot = (await api.simulate_get("/api/v1/snapshot")).json
            event = (await _replay(store, cursor - 1, sources))[0]
    collector = snapshot["collector"]
    health = collector if provider == LEGACY_PROVIDER else collector["sources"][0]
    assert health["lastReceivedAt"] == event["receivedAt"] == received, (
        "Only a journalled observation can advance the published receipt."
    )


@pytest.mark.asyncio
async def test_board_reads_only_installed_capabilities() -> None:
    """A query can advertise a reader without starting work or binding owners."""
    registry = mock.create_autospec(SessionRegistry, instance=True)
    registry.owners = mock.AsyncMock(
        return_value={
            "public": ExternalSessionRef(_SOURCE, _PRIVATE_WORKSPACE, "external")
        }
    )
    readers = [mock.AsyncMock() for _ in range(4)]
    ports = ReadCapabilities(
        activity=readers[0], agent=readers[1], recency=readers[2], background=readers[3]
    )
    board = BoardQueries(
        "w1", registry, ApiReaders(providers={(_SOURCE, _PRIVATE_WORKSPACE): ports})
    )
    rows: list[View] = [{"sessionId": "public"}]
    result = await board.snapshot({
        "sessions": rows,
        "collector": {
            "state": "following",
            "generation": 1,
            "lastReceivedAt": None,
            "lastError": None,
        },
    })
    views = await board.sessions(rows)
    assert result["sessions"] == views, "Both query paths agree."
    assert views[0]["supportedActions"] == ["activity", "agent", "recency"], (
        "Expose the installed reads."
    )
    assert registry.mock_calls == [mock.call.owners({"public"})] * 2, "Query only."
    for reader in readers:
        reader.assert_not_called()


@pytest.mark.asyncio
async def test_owner_batch_propagates_storage_failure(tmp_path: Path) -> None:
    """Losing ownership evidence cannot silently produce unbound sessions."""
    async with opened_store(tmp_path) as store:
        board = BoardQueries("w1", store.registry, ApiReaders())
        fault = OperationalError("private SQL", {}, Exception("private payload"))
        with (
            mock.patch.object(
                type(store.registry.engine), "connect", side_effect=fault
            ),
            pytest.raises(
                StorageUnavailableError, match=r"operation=session_binding\.owners"
            ) as raised,
        ):
            await board.sessions([{"sessionId": "s1"}])
        assert raised.value.__cause__ is fault, "Keep the database cause for diagnosis."


@pytest.mark.asyncio
async def test_owner_outage_cannot_publish_a_false_board(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Reject partial views and leave an interrupted replay batch resumable."""
    async with opened_store(tmp_path) as store:
        cursor = await store.ingest(_snapshot(1), await store.begin_generation())
        async with testing.ASGIConductor(create_app(store)) as api:
            with mock.patch.object(
                type(store.registry),
                "owners",
                side_effect=StorageUnavailableError("private SQL"),
            ):
                for path in ("/api/v1/snapshot", "/api/v1/sessions/s1", "/.json"):
                    response = await api.simulate_get(path)
                    assert response.status_code == 503, "Keep the last known board."
                    assert "private" not in response.text, "Hide private fault details."
                async with ctx.aclosing(
                    EventsResource(store).tail(cursor - 1)
                ) as stream:
                    with pytest.raises(StopAsyncIteration):
                        await anext(stream)
            (event,) = await _replay(store, cursor - 1, ApiReaders())
            assert event["cursor"] == cursor, "Retry the unacknowledged event."
    warning = (
        "operation=session_binding.owners category=storage_unavailable "
        f"batch_size=1 workspace_tag={identity_tag('w1')}"
    )
    assert_warning_contract(
        caplog,
        [("ishiban.board_api", warning)] * 4,
        secrets=("private SQL", "s1", "w1"),
    )
