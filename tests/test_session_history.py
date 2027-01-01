"""Check explicit history reads against a real journal and a scripted CLI."""

import asyncio
import contextlib
import inspect
import json
import typing as typ
from unittest import mock

import pytest
import storage_support
from batch_activity_support import seed_unknown_sessions
from cmd_mox import Invocation, Response
from falcon import testing
from session_history_support import (
    child_reader,
    child_reads,
    observe_newer,
    visible_history,
)

from ishiban import lody
from ishiban.api import create_app
from ishiban.history_facts import SessionHistory
from ishiban.lody_history import LodyHistoryReader
from ishiban.protocol import ProtocolError
from ishiban.session_history import SessionHistoryReader
from ishiban.session_read_results import ReadStatus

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
        reader, revision = await child_reader(store)
        first = await reader.read("child", revision)
        reopened = await reader.read("child", revision)
        assert reopened == first, "Preserve the scoped history."
        assert len(lody.invocations) == 1, "Reuse the warm selection."
        reader.forget("child", revision)
        await reader.read("child", revision)
        assert len(lody.invocations) == 2, "Explicit refresh must read again."


@pytest.mark.asyncio
async def test_history_route_refreshes_only_on_request(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """Only ``refresh=1`` makes the route start Lody again."""
    lody = cmd_mox.spy("lody").runs(_history)
    async with storage_support.opened_store(tmp_path) as store:
        _, revision = await child_reader(store)
        url = (
            f"/api/v1/studio/history?workspaceId=w1&sessionId=child&revision={revision}"
        )
        async with testing.ASGIConductor(create_app(store)) as client:
            for query, expected in (("", 1), ("", 1), ("&refresh=1", 2), ("", 2)):
                result = await client.get(url + query)
                assert result.status_code == 200, "Every request finds the session."
                assert len(lody.invocations) == expected, (
                    "Reuse the conversation until the operator asks again."
                )


@pytest.mark.asyncio
async def test_remote_history_has_no_total(tmp_path: Path, cmd_mox: CmdMox) -> None:
    """Lody omits ``total`` for a session on another machine."""
    reply = {
        "ok": True,
        "workspaceId": "w1",
        "sessionId": "child",
        "hasMore": True,
        "returned": 1,
        "entries": [{"index": 9, "id": "m9", "role": "user", "text": "Latest"}],
    }
    cmd_mox.stub("lody").returns(stdout=json.dumps(reply))
    async with storage_support.opened_store(tmp_path) as store:
        _, revision = await child_reader(store)
        async with testing.ASGIConductor(create_app(store)) as client:
            result = await client.get(
                "/api/v1/studio/history?workspaceId=w1&sessionId=child"
                f"&revision={revision}"
            )
    assert result.status_code == 200, "A missing total is not an outage."
    assert (result.json["total"], result.json["hasMore"]) == (None, True), (
        "Report the omission without inventing a count."
    )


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
            await observe_newer(store, session_id)
            return visible_history(session_id, "Late reply")

        reader, revision = await child_reader(store, observe)
        result = await reader.read("child", revision)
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
        result = await reader.read("child", revision)
        assert result.value is not None, "Accept the verified reply."
        assert result.value.entries[0].role == "system", (
            "A visible completion must not reject the entire history response."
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
        older = asyncio.create_task(reader.read("child", revision))
        await asyncio.wait_for(started.wait(), timeout=1)
        try:
            reader.forget("child", revision)
            refreshed = await reader.read("child", revision)
        finally:
            release.set()
        await older
        cached = await reader.read("child", revision)
        assert cached == refreshed, "Late stale text must not displace refreshed text."
        assert calls == 2, "The refreshed conversation must come from the cache."


@pytest.mark.asyncio
async def test_one_deadline_covers_queueing(tmp_path: Path) -> None:
    """A third reader gives up while both slots are still held."""
    release = asyncio.Event()
    both_held = asyncio.Event()
    active = 0

    async def hold(session_id: str, _revision: int) -> SessionHistory:
        """Occupy a slot until the test releases it, even past its deadline.

        A provider that is slow to honour cancellation keeps its slot, so the
        queued reader's deadline passes while it is still waiting.

        Returns
        -------
        SessionHistory
            A valid reply, so a holder that finishes is a success.
        """
        nonlocal active
        active += 1
        if active == 2:
            both_held.set()
        while not release.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await release.wait()
        return visible_history(session_id)

    async with storage_support.opened_store(tmp_path) as store:
        reads, revision = await child_reads(store, hold)
        reader = SessionHistoryReader(reads, deadline_seconds=0.5)
        async with asyncio.timeout(5):
            holders = [
                asyncio.create_task(reader.read("child", revision)) for _ in range(2)
            ]
            try:
                await both_held.wait()
                queued = await reader.read("child", revision)
                assert (queued.status, queued.reason) == (
                    ReadStatus.UNAVAILABLE,
                    "deadline",
                ), "The deadline must include the wait for a slot."
                assert active == 2, "Never exceed two concurrent provider reads."
                assert not any(holder.done() for holder in holders), (
                    "Both slots must stay held until after the queued read ends."
                )
            finally:
                release.set()
            held = await asyncio.gather(*holders)
    assert {result.status for result in held} == {ReadStatus.EMPTY}, (
        "The queued deadline must not disturb the reads that hold the slots."
    )


@pytest.mark.asyncio
async def test_adapter_sends_a_fixed_argument_vector() -> None:
    """The runner receives the bounded history command and nothing else."""
    reply = {
        "ok": True,
        "workspaceId": "w1",
        "sessionId": "child",
        "returned": 0,
        "entries": [],
        "hasMore": False,
    }
    runner = mock.AsyncMock(return_value=json.dumps(reply).encode())
    history = await LodyHistoryReader("w1", "w1", runner=runner).read("child", 1)
    assert history == SessionHistory("child", None, ()), "Decode the bounded reply."
    runner.assert_awaited_once_with((
        "session",
        "history",
        "child",
        "--workspace",
        "w1",
        "--limit",
        "250",
        "--json",
    ))


def test_default_runner_limit_configuration() -> None:
    """Production reads get fixed output, time and framing limits."""
    runner = inspect.signature(LodyHistoryReader).parameters["runner"].default
    limits = lody.ReadLimits(4 * 1024 * 1024, 30.0, allow_transport_logs=True)
    assert runner.func is lody.read_json_object, "Use the bounded object reader."
    assert not runner.args, "Pass nothing but the limits."
    assert runner.keywords == {"limits": limits}, "Bound the output, time and framing."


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
