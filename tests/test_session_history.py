"""Check explicit history reads against a real journal and a scripted CLI."""

import asyncio
import json
import time
import typing as typ
from unittest import mock

import falcon
import pytest
import storage_support
from batch_activity_support import seed_unknown_sessions
from cmd_mox import Invocation, Response
from falcon import testing

from ishiban import session_history
from ishiban.api import create_app
from ishiban.session_history import SessionHistoryResource, _History, _Message

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox

    from ishiban.storage import Store


def _history(invocation: Invocation) -> Response:
    """Model one valid and one foreign history response.

    Returns
    -------
    Response
        Visible text plus an author field that must remain private.
    """
    session = invocation.args[2]
    assert invocation.args == [
        "session",
        "history",
        session,
        "--workspace",
        "w1",
        "--limit",
        "250",
        "--json",
    ], "Only bounded history reads are permitted."
    return Response(
        stdout=json.dumps({
            "ok": True,
            "workspaceId": "w1" if session == "child" else "foreign",
            "sessionId": session,
            "total": 2,
            "returned": 1,
            "entries": [
                {
                    "index": 1,
                    "id": "m1",
                    "role": "assistant",
                    "author": {"name": "Example", "userId": "private", "turnId": "t1"},
                    "timestamp": 1700000000000,
                    "text": "A visible reply",
                }
            ],
        })
    )


async def _reader_for_child(store: Store) -> tuple[SessionHistoryResource, int]:
    """Seed one selected child and return its verified history reader.

    Returns
    -------
    tuple[SessionHistoryResource, int]
        Resource and current journal revision for the child.
    """
    await seed_unknown_sessions(store, ["child"])
    row = await store.session_projection("child")
    assert row is not None, "The selected session must exist."
    return SessionHistoryResource(store, "w1"), int(str(row["lastEventId"]))


@pytest.mark.asyncio
async def test_history_scope(tmp_path: Path, cmd_mox: CmdMox) -> None:
    """Only current, explicitly selected workspace members can return text."""
    lody = cmd_mox.spy("lody").runs(_history)
    async with storage_support.opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["child", "bad"])
        before = storage_support.as_snapshot(await store.snapshot())
        async with testing.ASGIConductor(create_app(store)) as client:
            url = "/api/v1/studio/history?workspaceId=w1&sessionId="
            assert (await client.get(url + "absent&revision=1")).status_code == 404, (
                "Unknown session."
            )
            assert (await client.get(url + "child&revision=999")).status_code == 409, (
                "Reject stale reads."
            )
            for row in before["sessions"]:
                result = await client.get(
                    f"{url}{row['sessionId']}&revision={row['lastEventId']}"
                )
                if row["sessionId"] == "bad":
                    assert result.status_code == 503, "Reject a foreign Lody response."
                else:
                    assert result.status_code == 200, "Serve visible history."
                    assert result.json["entries"][0]["text"] == "A visible reply", (
                        "Preserve prose."
                    )
                    assert "private" not in result.text, (
                        "Drop private author identifiers."
                    )
                    assert result.headers["cache-control"] == "no-store", (
                        "No browser cache."
                    )
            assert len(lody.invocations) == 2, (
                "Skip invalid reads before spawning Lody."
            )
            assert storage_support.as_snapshot(await store.snapshot()) == before, (
                "Preserve the journal."
            )


@pytest.mark.asyncio
async def test_history_reuse(tmp_path: Path, cmd_mox: CmdMox) -> None:
    """Reopening an unchanged session reuses its history until an explicit reload."""
    lody = cmd_mox.spy("lody").runs(_history)
    async with storage_support.opened_store(tmp_path) as store:
        reader, revision = await _reader_for_child(store)
        first = await reader.read("child", revision, refresh=False)
        reopened = await reader.read("child", revision, refresh=False)
        assert reopened == first, "Preserve the scoped history."
        assert len(lody.invocations) == 1, "Reuse the warm selection."
        await reader.read("child", revision, refresh=True)
        assert len(lody.invocations) == 2, "Explicit refresh must read again."


@pytest.mark.asyncio
async def test_history_revision_race(
    tmp_path: Path, cmd_mox: CmdMox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An observation arriving during a slow command invalidates its result."""
    cmd_mox.stub("lody").runs(_history)
    async with storage_support.opened_store(tmp_path) as store:
        projections = mock.AsyncMock(
            side_effect=[{"lastEventId": 1}, {"lastEventId": 2}]
        )
        monkeypatch.setattr(store, "session_projection", projections)
        reader = SessionHistoryResource(store, "w1")
        with pytest.raises(falcon.HTTPConflict):
            await reader.read("child", 1, refresh=False)
        assert projections.await_count == 2, "Recheck after the subprocess returns."


@pytest.mark.asyncio
async def test_visible_system_completion_is_accepted(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """Installed Lody 0.118.1 includes visible system completion entries."""
    cmd_mox.mock("lody").with_args(
        "session", "history", "child", "--workspace", "w1", "--limit", "250", "--json"
    ).returns(
        stdout=json.dumps({
            "ok": True,
            "workspaceId": "w1",
            "sessionId": "child",
            "total": 1,
            "returned": 1,
            "entries": [
                {
                    "index": 0,
                    "id": "completion",
                    "role": "system",
                    "timestamp": 1700000000000,
                    "text": json.dumps({
                        "type": "operation_completion",
                        "completion": {"status": "completed"},
                    }),
                }
            ],
        })
    )
    async with storage_support.opened_store(tmp_path) as store:
        reader, revision = await _reader_for_child(store)
        result = await reader.read("child", revision, refresh=False)
        assert result.entries[0].role == "system", (
            "A visible completion must not reject the entire history response."
        )


@pytest.mark.asyncio
async def test_history_text_is_evicted_without_another_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cmd_mox: CmdMox
) -> None:
    """A worker must release cached prose after fifteen seconds while idle."""
    cmd_mox.stub("lody").runs(_history)
    real_clock = time.monotonic
    clock_offset = 0.0
    monkeypatch.setattr(
        session_history.time, "monotonic", lambda: real_clock() + clock_offset
    )
    async with storage_support.opened_store(tmp_path) as store:
        reader, revision = await _reader_for_child(store)
        await reader.read("child", revision, refresh=False)
        assert reader._recent, "The successful read should initially be cached."
        clock_offset = 16.0
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not reader._recent, (
            "Expired message text must leave the worker without a repeat request."
        )


@pytest.mark.asyncio
async def test_late_read_cannot_replace_newer_refresh(tmp_path: Path) -> None:
    """A slow first read must not overwrite a completed explicit refresh."""
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def load(_session: str) -> _History:
        """Return an older result only after the refresh has completed.

        Returns
        -------
        _History
            Controlled old or new visible history.
        """
        nonlocal calls
        calls += 1
        is_first = calls == 1
        if is_first:
            started.set()
            await release.wait()
        text = "old" if is_first else "new"
        return _History(
            ok=True,
            workspace_id="w1",
            session_id="child",
            total=1,
            returned=1,
            entries=[_Message(0, text, "assistant", text)],
        )

    async with storage_support.opened_store(tmp_path) as store:
        reader, revision = await _reader_for_child(store)
        with mock.patch.object(reader, "_load", side_effect=load):
            older = asyncio.create_task(reader.read("child", revision, refresh=False))
            await asyncio.wait_for(started.wait(), timeout=1)
            try:
                refreshed = await reader.read("child", revision, refresh=True)
            finally:
                release.set()
            await older
            cached = await reader.read("child", revision, refresh=False)
        assert cached == refreshed, "Late stale text must not displace refreshed text."


@pytest.mark.asyncio
async def test_history_translates_non_legacy_public_id(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """Non-legacy sessions read Lody using their bound external ID and workspace."""
    from ishiban.session_registry import ExternalSessionRef

    def _remote_history(invocation: Invocation) -> Response:
        assert invocation.args == [
            "session",
            "history",
            "ext-child",
            "--workspace",
            "remote-ws",
            "--limit",
            "250",
            "--json",
        ], "History must query the recorded external ID and upstream workspace."
        return Response(
            stdout=json.dumps({
                "ok": True,
                "workspaceId": "remote-ws",
                "sessionId": "ext-child",
                "total": 1,
                "returned": 1,
                "entries": [
                    {
                        "index": 0,
                        "id": "m1",
                        "role": "assistant",
                        "text": "Remote reply",
                    }
                ],
            })
        )

    lody = cmd_mox.spy("lody").runs(_remote_history)
    async with storage_support.opened_store(tmp_path) as store:
        from ishiban.domain import Envelope, ObservedSession

        journal = store.journal("peer", upstream_workspace="remote-ws")
        generation = await journal.begin_generation()
        event = Envelope(
            version=1,
            stream_id="peer-stream",
            observed_at=1,
            workspace_id="remote-ws",
            sequence=1,
            type="snapshot",
            session_id="ext-child",
            session=ObservedSession(
                session_id="ext-child",
                machine_id="machine",
                title="Remote",
                state="unknown",
                source="metadata",
            ),
        )
        await journal.ingest(event, generation)
        ref = ExternalSessionRef("peer", "remote-ws", "ext-child")
        ids = await store.registry.bind(ref)
        public_id = ids.session_id
        assert public_id != "ext-child", "Non-legacy binding must allocate a public ID."
        row = await store.session_projection(public_id)
        assert row is not None, "Seeded public session must have a projection."
        async with testing.ASGIConductor(create_app(store)) as client:
            result = await client.get(
                f"/api/v1/studio/history?workspaceId=w1&sessionId={public_id}&revision={row['lastEventId']}"
            )
            assert result.status_code == 200, "Translated read must succeed."
            assert result.json["sessionId"] == public_id, (
                "Response must remain keyed by the public session ID."
            )
            assert result.json["entries"][0]["text"] == "Remote reply", (
                "Visible reply must pass through."
            )
        assert len(lody.invocations) == 1, "Exactly one CLI read should run."
