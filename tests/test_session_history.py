"""Check explicit history reads against a real journal and a scripted CLI."""

import asyncio
import json
import time
import typing as typ

import msgspec
import pytest
import storage_support
from batch_activity_support import seed_unknown_sessions
from cmd_mox import Invocation, Response
from falcon import testing
from session_history_support import (
    child_reader,
    current_generation,
    visible_history,
)

from ishiban import session_history
from ishiban.api import create_app
from ishiban.lody_history import LodyHistoryReader
from ishiban.protocol import ProtocolError
from ishiban.session_read_results import ReadStatus

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox

    from ishiban.history_facts import SessionHistory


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
        reader, revision = await child_reader(store)
        first = await reader.read("child", revision, refresh=False)
        reopened = await reader.read("child", revision, refresh=False)
        assert reopened == first, "Preserve the scoped history."
        assert len(lody.invocations) == 1, "Reuse the warm selection."
        await reader.read("child", revision, refresh=True)
        assert len(lody.invocations) == 2, "Explicit refresh must read again."


@pytest.mark.asyncio
async def test_history_revision_race(tmp_path: Path) -> None:
    """An observation arriving during a slow command invalidates its result."""
    async with storage_support.opened_store(tmp_path) as store:

        async def observe(session_id: str, _revision: int) -> SessionHistory:
            """Commit newer evidence before the provider's reply arrives.

            Returns
            -------
            SessionHistory
                Prose read at the superseded board revision.
            """
            newer = storage_support.observed_session(state="running")
            event = storage_support.envelope(
                2,
                options=storage_support.EventOptions(
                    stream_id="batch-test",
                    session=msgspec.structs.replace(newer, session_id=session_id),
                ),
            )
            await store.ingest(
                msgspec.structs.replace(event, session_id=session_id),
                await current_generation(store, session_id),
            )
            return visible_history(session_id, "Late reply")

        reader, revision = await child_reader(store, observe)
        result = await reader.read("child", revision, refresh=False)
        assert (result.status, result.value) == (ReadStatus.STALE, None), (
            "Recheck after the provider returns."
        )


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
        reader, revision = await child_reader(store)
        result = await reader.read("child", revision, refresh=False)
        assert result.value is not None, "Accept the verified reply."
        assert result.value.entries[0].role == "system", (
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
        reader, revision = await child_reader(store)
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

    async def load(session_id: str, _revision: int) -> SessionHistory:
        """Return an older result only after the refresh has completed.

        Returns
        -------
        SessionHistory
            Controlled old or new visible history.
        """
        nonlocal calls
        calls += 1
        is_first = calls == 1
        if is_first:
            started.set()
            await release.wait()
        return visible_history(session_id, "old" if is_first else "new")

    async with storage_support.opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, load)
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
async def test_one_deadline_covers_queueing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A third reader waits for a slot within the same bounded lifetime."""
    monkeypatch.setattr(session_history, "DEADLINE_SECONDS", 0.2)
    release = asyncio.Event()
    active = 0
    peak = 0

    async def hold(session_id: str, _revision: int) -> SessionHistory:
        """Occupy a slot until the deadline or an explicit release.

        Returns
        -------
        SessionHistory
            Never reached before the deadline in this trace.
        """
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await release.wait()
        finally:
            active -= 1
        return visible_history(session_id)

    async with storage_support.opened_store(tmp_path) as store:
        reader, revision = await child_reader(store, hold)
        async with asyncio.timeout(5):
            results = await asyncio.gather(
                *(reader.read("child", revision, refresh=True) for _ in range(3))
            )
        assert {result.status for result in results} == {ReadStatus.UNAVAILABLE}, (
            "Queueing cannot extend the deadline."
        )
        assert peak <= 2, "Never exceed two concurrent provider reads."


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id", ["", " child", "child ", "--workspace"])
async def test_adapter_rejects_unsafe_identities(
    session_id: str, cmd_mox: CmdMox
) -> None:
    """An identity that the CLI could read as an option never starts a process."""
    lody = cmd_mox.spy("lody").runs(_history)
    with pytest.raises(ProtocolError):
        await LodyHistoryReader("w1", "w1").read(session_id, 1)
    assert not lody.invocations, "Reject the identity before spawning."
