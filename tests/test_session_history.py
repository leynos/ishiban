"""Check explicit history reads against a real journal and a scripted CLI."""

import json
import typing as typ
from unittest import mock

import falcon
import pytest
import storage_support
from batch_activity_support import seed_unknown_sessions
from cmd_mox import Invocation, Response
from falcon import testing

from ishiban.api import create_app
from ishiban.session_history import SessionHistoryResource

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox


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
        await seed_unknown_sessions(store, ["child"])
        row = await store.session_projection("child")
        assert row is not None, "Fixture must establish a real observation."
        revision = int(str(row["lastEventId"]))
        reader = SessionHistoryResource(store, "w1")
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
