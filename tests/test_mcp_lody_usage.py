"""Check the shared command counts and their HTTP and MCP report."""

import asyncio
import contextlib
import dataclasses as dc
import operator
import typing as typ

import httpx2
import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.api import create_app
from ishiban.cached_lody_reads import CachedLodyReads, CachedReadPolicy
from ishiban.lody_admission import ACTIVE, Admission, DeferredError, shared_budget
from ishiban.lody_allowance import WINDOW_SECONDS
from ishiban.lody_budget import Lane
from ishiban.lody_usage import MAX_OPERATIONS, OVERFLOW, Usage, note_reuse
from ishiban.lody_usage_api import read_usage
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import opened_store

if typ.TYPE_CHECKING:
    import pathlib


_SESSION = "session-that-must-stay-private"
_LIST = Lane("session.list")
_SHOW = Lane.parse(("session", "show", "--", _SESSION))


async def _reply(payload: bytes) -> bytes:
    """Answer one online command.

    Returns
    -------
    bytes
        The payload that the CLI would print.
    """
    return await asyncio.sleep(0, result=payload)


_usage = operator.attrgetter("usage")


@pytest.mark.asyncio
async def test_each_outcome_is_counted_once(tmp_path: pathlib.Path) -> None:
    """Completions, failures, refusals and deferrals stay separate."""
    now = 1000.0
    worker = Admission(tmp_path, clock=lambda: now)
    await worker.read(_SHOW, lambda: _reply(b'{"ok":true}'))
    with pytest.raises(DeferredError):
        await worker.start(_SHOW)
    now += 10
    await worker.read(_SHOW, lambda: _reply(b'{"ok":false,"error":{}}'))
    now += 200
    await worker.read(
        _SHOW,
        lambda: _reply(
            b'{"ok":false,"error":{"streamsContext":{"originalCode":"rate_limited"}}}'
        ),
    )
    restarted = Admission(tmp_path, clock=lambda: now)
    rows = (await restarted.apply(_usage)).rows()
    (row,) = rows
    assert row.pop("operation") == "session.show", "Name only the operation."
    assert list(row.values()) == [3, 1, 1, 1, 1, 0], (
        "A restart keeps one total per outcome."
    )


@pytest.mark.asyncio
async def test_a_cancelled_command_counts_as_failed(tmp_path: pathlib.Path) -> None:
    """Cancellation ends the start instead of leaving it open."""
    worker = Admission(tmp_path)
    has_started = asyncio.Event()

    async def wait() -> bytes:
        """Run until the caller cancels.

        Returns
        -------
        bytes
            Never returned.
        """
        has_started.set()
        await asyncio.Event().wait()
        return b""

    task = asyncio.create_task(worker.read(_SHOW, wait))
    await has_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    tally = (await worker.apply(_usage)).operations["session.show"]
    assert (tally.starts, tally.failed) == (1, 1), "The start has one outcome."


@pytest.mark.asyncio
async def test_cache_hits_join_the_next_write(tmp_path: pathlib.Path) -> None:
    """A hit writes nothing itself and survives a failed budget write."""
    with shared_budget(tmp_path / "state", "leynos"):
        admission = ACTIVE.get()
        assert admission is not None, "The scope binds an admission."
        note_reuse("session.show")
        note_reuse("session.show")
        assert not admission.directory.exists(), "A hit alone touches no file."
        admission.directory.mkdir(parents=True)
        path = admission.directory / "budget.json"
        path.write_bytes(b"{")
        with pytest.raises(DeferredError):
            await admission.apply(_usage)
        path.unlink()
        tally = (await admission.apply(_usage)).operations["session.show"]
        assert tally.reused == 2, "The hits wait for a write that succeeds."
        tally = (await admission.apply(_usage)).operations["session.show"]
        assert tally.reused == 2, "Each hit counts once."


@pytest.mark.asyncio
async def test_a_report_shows_pending_hits_without_a_write(
    tmp_path: pathlib.Path,
) -> None:
    """Reading the totals changes neither the file nor what is pending."""
    with shared_budget(tmp_path / "state", "leynos"):
        admission = ACTIVE.get()
        assert admission is not None, "The scope binds an admission."
        note_reuse("session.show")
        for _ in range(2):
            body = await read_usage({})
            (row,) = typ.cast("list[dict[str, object]]", body["operations"])
            assert row["reused"] == 1, "Include the pending hit."
        assert not (admission.directory / "budget.json").exists(), "Write nothing."
        tally = (await admission.apply(_usage)).operations["session.show"]
    assert tally.reused == 1, "The next change still stores it, once."


@pytest.mark.asyncio
async def test_a_cached_reader_reports_its_hits(tmp_path: pathlib.Path) -> None:
    """A repeated read runs the loader once and counts one reuse."""
    loads: list[str] = []

    async def load(key: str) -> str:
        """Record one provider read.

        Returns
        -------
        str
            The value for this key.
        """
        loads.append(key)
        return await asyncio.sleep(0, result=key)

    policy = CachedReadPolicy(4, 1, 300.0, 30.0, operation="session.show")
    reader = CachedLodyReads[str, str](policy, lambda: 0.0, load)
    with shared_budget(tmp_path / "state", "leynos"):
        admission = ACTIVE.get()
        assert admission is not None, "The scope binds an admission."
        await reader.read("one")
        await reader.read("one")
        usage = await admission.apply(_usage)
    await reader.close()
    assert loads == ["one"], "The second read needs no provider."
    assert usage.operations["session.show"].reused == 1, "Count the second read."


def test_a_hit_outside_a_budget_is_ignored() -> None:
    """Library callers without a shared budget need no setup."""
    note_reuse("session.show")


@given(st.lists(st.text(max_size=8), max_size=80))
def test_operation_names_stay_bounded(names: list[str]) -> None:
    """Every count is kept, however many names arrive."""
    usage = Usage()
    for name in names:
        usage.count(name, "starts", 1.0)
    assert len(usage.operations) <= MAX_OPERATIONS + 1, "Storage is bounded."
    assert sum(t.starts for t in usage.operations.values()) == len(names), (
        "Names beyond the bound share one total."
    )
    if len(set(names)) > MAX_OPERATIONS + 1:
        assert OVERFLOW in usage.operations, "The shared total has a fixed name."


@pytest.mark.asyncio
async def test_http_and_mcp_report_the_same_counts(tmp_path: pathlib.Path) -> None:
    """Both entry points omit identifiers and mark bytes as unknown."""
    with shared_budget(tmp_path / "state", "leynos", interactive=True):
        admission = ACTIVE.get()
        assert admission is not None, "The scope binds an admission."
        await admission.read(_SHOW, lambda: _reply(b'{"ok":true}'))
        async with (
            opened_store(tmp_path) as store,
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
            httpx2.AsyncClient(base_url=origin) as web,
        ):
            response = await web.get("/api/v1/lody-usage")
            body = response.json()
            result = await client.call_tool("lody_usage", {})
            assert result.structuredContent == body, result.content
            assert body["operations"][0]["starts"] == 1, "Report the shared file."
            assert body["transferredBytes"] is None, "Counts are not traffic."
            assert response.headers["cache-control"] == "no-store", "Never cache."
            assert _SESSION not in response.text, "Report no identifiers."
            (admission.directory / "budget.json").write_bytes(b"{")
            response = await web.get("/api/v1/lody-usage")
            assert response.status_code == 503, "An unreadable file is not zero."
            result = await client.call_tool("lody_usage", {})
            assert result.isError, "MCP reports the same failure."


@pytest.mark.parametrize(
    ("limit", "available"),
    [(1000, None), (85, "1970-01-01T01:16:40+00:00"), (0, None)],
)
@pytest.mark.asyncio
async def test_both_reports_describe_the_optional_allowance(
    tmp_path: pathlib.Path, limit: int, available: str | None
) -> None:
    """Report the estimate and recovery without writing the shared file."""
    now = [1000.0]
    worker = Admission(tmp_path / "budget", clock=lambda: now[0], optional_limit=limit)
    lane = Lane("session.status")
    with contextlib.suppress(DeferredError):
        await worker.start(lane)
    stored = (worker.directory / "budget.json").read_bytes()
    now[0] += 60
    with ACTIVE.set(dc.replace(worker, interactive=True)):
        async with (
            opened_store(tmp_path) as store,
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
            httpx2.AsyncClient(base_url=origin) as web,
        ):
            body = (await web.get("/api/v1/lody-usage")).json()
            result = await client.call_tool("lody_usage", {})
            now[0] += 10_000
            later = (await web.get("/api/v1/lody-usage")).json()
    assert result.structuredContent == body, "Both entry points agree."
    allowance = body["optionalAllowance"]
    assert allowance["limitKilobytes"] == limit, "Report the configured limit."
    assert allowance["chargedKilobytes"] == (85 if limit else 0), "Add charges."
    assert allowance["chargedStarts"] == bool(limit), "Count the charges."
    assert allowance["measuredStarts"] == 0, "The start has not ended."
    assert allowance["windowSeconds"] == WINDOW_SECONDS, "Name the window."
    assert allowance["availableAt"] == available, "Say when it next opens."
    assert later["optionalAllowance"]["chargedKilobytes"] == 0, "The hour passed."
    assert (worker.directory / "budget.json").read_bytes() == stored, "Only read."


@pytest.mark.asyncio
async def test_usage_needs_a_shared_budget(tmp_path: pathlib.Path) -> None:
    """A server outside the CLI has no counts to report."""
    async with (
        opened_store(tmp_path) as store,
        served(create_app(store)) as origin,
        httpx2.AsyncClient(base_url=origin) as web,
    ):
        response = await web.get("/api/v1/lody-usage")
        assert response.status_code == 503, "Do not invent empty totals."
