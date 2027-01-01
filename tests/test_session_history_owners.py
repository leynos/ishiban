"""Prove that visible history comes only from each session's registered owner."""

import contextlib
import sqlite3
import typing as typ
from unittest import mock

import pytest
from batch_activity_support import seed_unknown_sessions
from falcon import testing
from read_count_assertions import counted_reads
from session_history_support import (
    request_history,
    revision_of,
    visible_history,
)
from storage_support import as_snapshot, opened_store
from test_session_reads import _remote

from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.domain import StorageUnavailableError
from ishiban.lody_history import LodyHistoryReader
from ishiban.session_history import SessionHistoryReader
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_read_results import ReadStatus
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.storage.session_queries import session_queries

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.history_facts import SessionHistory
    from ishiban.storage import Store


@pytest.fixture
def default_history(monkeypatch: pytest.MonkeyPatch) -> mock.AsyncMock:
    """Watch the default Lody adapter for an accidental fallback.

    Returns
    -------
    mock.AsyncMock
        A spy answering for the upstream session ``s1``.
    """
    spy = mock.AsyncMock(return_value=visible_history("s1", "Default reply"))
    monkeypatch.setattr(LodyHistoryReader, "read", spy)
    return spy


def _peer(history: cabc.Callable[..., object] | None) -> ApiReaders:
    """Configure a peer named ``local`` for the upstream workspace ``remote``.

    Returns
    -------
    ApiReaders
        For example, a peer without history still has its other reads.
    """
    ports = ReadCapabilities(
        activity=mock.AsyncMock(), history=typ.cast("typ.Any", history)
    )
    return ApiReaders(providers={("local", "remote"): ports})


@pytest.mark.asyncio
async def test_colliding_upstream_ids_read_their_own_owner(
    tmp_path: Path, default_history: mock.AsyncMock
) -> None:
    """Two sessions named s1 upstream keep separate public conversations."""
    peer = mock.AsyncMock(return_value=visible_history("s1", "Peer reply"))
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
        public = await _remote(store, "local")
        before = as_snapshot(await store.snapshot())
        async with testing.ASGIConductor(create_app(store, sources=_peer(peer))) as api:
            remote = await request_history(api, store, public)
            assert remote.status_code == 200, "The peer supplies its own history."
            assert remote.json["workspaceId"] == "w1", (
                "Publish the board workspace, never the private upstream one."
            )
            assert remote.json["sessionId"] == public, "Keep the public identity."
            assert remote.json["entries"][0]["text"] == "Peer reply", (
                "Return the owner's prose."
            )
            assert "remote" not in remote.text, "Hide the upstream workspace."
            default_history.assert_not_awaited()
            original = await request_history(api, store, "s1")
            assert original.json["entries"][0]["text"] == "Default reply", (
                "The original session still uses its own provider."
            )
            after = as_snapshot(await store.snapshot())
            assert after == before, "Leave the journal alone."
        peer.assert_awaited_once_with("s1", mock.ANY)
        default_history.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sources", "status"),
    [
        pytest.param(_peer(None), 501, id="no-capability"),
        pytest.param(ApiReaders(), 503, id="no-provider"),
        pytest.param(
            _peer(mock.AsyncMock(side_effect=ConnectionError)), 503, id="offline"
        ),
        pytest.param(
            _peer(mock.AsyncMock(return_value=visible_history("other", "Foreign"))),
            503,
            id="foreign-session",
        ),
    ],
)
async def test_failed_owner_never_falls_back(
    tmp_path: Path, default_history: mock.AsyncMock, sources: ApiReaders, status: int
) -> None:
    """An unusable peer reports its own outcome without invoking the default CLI."""
    async with opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            result = await request_history(api, store, public)
        assert result.status_code == status, "Distinguish unsupported from an outage."
        assert "Foreign" not in result.text, "Never publish another session's prose."
    default_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_unbound_session_has_no_history(
    tmp_path: Path, default_history: mock.AsyncMock
) -> None:
    """A session without a registered owner cannot borrow the primary's reader."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
    with (
        contextlib.closing(sqlite3.connect(tmp_path / "ishiban.sqlite3")) as connection,
        connection,
    ):
        connection.execute("DELETE FROM session_bindings WHERE session_id='s1'")
    async with (
        opened_store(tmp_path) as store,
        testing.ASGIConductor(create_app(store)) as api,
    ):
        result = await request_history(api, store, "s1")
        assert result.status_code == 404, "A missing owner is not an outage."
        detail = await api.simulate_get(
            "/api/v1/session-detail", params={"sessionId": "s1"}
        )
        assert detail.json["session"]["supportedActions"] == [], "Offer no history."
    default_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_history_is_a_success(tmp_path: Path) -> None:
    """A verified empty conversation differs from every failure."""
    sources = _peer(mock.AsyncMock(return_value=visible_history("s1")))
    async with opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            result = await request_history(api, store, public)
            assert result.status_code == 200, "Empty is not unavailable."
            assert (result.json["total"], result.json["entries"]) == (0, []), (
                "Publish the verified absence of messages."
            )
            detail = await api.simulate_get(
                "/api/v1/session-detail", params={"sessionId": public}
            )
            assert "history" in detail.json["session"]["supportedActions"], (
                "Advertise the installed reader."
            )


def _peer_reader(
    store: Store, history: cabc.Callable[..., object]
) -> SessionHistoryReader:
    """Route the peer's history without starting the application.

    Returns
    -------
    SessionHistoryReader
        A reader bound to the seeded peer only.
    """
    return SessionHistoryReader(
        SessionReads(
            session_queries(store), _peer(history).providers, events=READ_EVENTS
        )
    )


@pytest.mark.asyncio
async def test_reconnect_during_a_read_rejects_its_reply(tmp_path: Path) -> None:
    """A reply from an earlier connection cannot be published or cached."""
    async with opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        journal = store.journal("local", upstream_workspace="remote")

        async def reconnect(session_id: str, _revision: int) -> SessionHistory:
            """Replace the owner's connection before its first reply arrives.

            Returns
            -------
            SessionHistory
                Prose belonging to the superseded connection.
            """
            await journal.begin_generation()
            return visible_history(session_id, "Late reply")

        reader = _peer_reader(store, reconnect)
        revision = await revision_of(store, public)
        result = await reader.read(public, revision)
        assert result.status == ReadStatus.STALE, "Fence the connection."
        assert result.value is None, "Discard the late prose."
        assert not reader._cache.keys(), "Never retain a superseded reply."


@pytest.mark.asyncio
async def test_reconnect_retires_cached_history(tmp_path: Path) -> None:
    """A cached conversation cannot outlive the connection that supplied it."""
    async with opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        history = mock.AsyncMock(return_value=visible_history("s1", "Reply"))
        reader = _peer_reader(store, history)
        revision = await revision_of(store, public)
        first = await reader.read(public, revision)
        await reader.read(public, revision)
        assert history.await_count == 1, "Reuse an unchanged binding."
        journal = store.journal("local", upstream_workspace="remote")
        await journal.begin_generation()
        with counted_reads("session_history.stale"):
            confirmed = await reader.confirm(public, revision, first)
        assert confirmed.status == ReadStatus.STALE, "Reject the joined old reply."
        await reader.read(public, revision)
        assert history.await_count == 2, "Ask the new connection again."


@pytest.mark.asyncio
async def test_storage_failure_is_unavailable() -> None:
    """Unreadable ownership evidence cannot be mistaken for a missing session."""
    history = mock.AsyncMock()
    queries = mock.Mock(workspace_id="w1")
    queries.projection = mock.AsyncMock(side_effect=StorageUnavailableError)
    reader = SessionHistoryReader(SessionReads(queries, _peer(history).providers))
    result = await reader.read("s1", 1)
    assert result.status == ReadStatus.UNAVAILABLE, "Report a temporary outage."
    history.assert_not_awaited()
