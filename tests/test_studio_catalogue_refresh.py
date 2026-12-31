"""Prove that Studio catalogues finish under the shared Lody budget (#209)."""

import asyncio
import typing as typ

import httpx2
import pytest
import pytest_asyncio

from ishiban.api import create_app
from ishiban.api_routes import AppConfig
from tests.catalogue_refresh_support import RESOURCES, RefreshRig, machine, settled
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import opened_store

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.studio_service import StudioService

_ROUTE = "/api/v1/studio/lody-catalogues"
_LIMITED = '{"ok":false,"error":{"streamsContext":{"originalCode":"rate_limited"}}}'
_EMPTY = '{"ok":true,"workspaceId":"ws-1","items":[]}'
_BROKEN = '{"ok":false,"error":"no"}'


@pytest.fixture
def rig(tmp_path: pathlib.Path) -> RefreshRig:
    """Provide a cold cache and an unused budget.

    Returns
    -------
    RefreshRig
        Controls for time, slots and answers.
    """
    return RefreshRig(tmp_path / "rig")


@pytest_asyncio.fixture
async def service(rig: RefreshRig) -> cabc.AsyncIterator[StudioService]:
    """Provide one service inside the production budget.

    Yields
    ------
    StudioService
        A service that closes after the test.
    """
    with rig.budget():
        live = rig.service()
        await live.initialize()
        try:
            yield live
        finally:
            await live.close()


async def _payload(
    service: StudioService, *, refresh: bool = False
) -> dict[str, typ.Any]:
    """Read the catalogues, failing instead of waiting for a whole schedule.

    Returns
    -------
    dict
        The shared HTTP and MCP payload.
    """
    async with asyncio.timeout(20):
        return (await service.get_lody_catalogues(force_refresh=refresh)).payload


async def _finished(rig: RefreshRig, service: StudioService) -> dict[str, typ.Any]:
    """Start a refresh and grant the slots for its other four components.

    Returns
    -------
    dict
        The payload once nothing is left to wait for.
    """
    await _payload(service)
    rig.grant(4)
    return await settled(lambda: _payload(service))


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["http", "mcp"])
async def test_a_cold_refresh_completes_through_each_entry_point(
    tmp_path: pathlib.Path, rig: RefreshRig, entry: str
) -> None:
    """Five commands suffice, and no request waits for the later slots."""
    with rig.budget():
        config = AppConfig(studio_service=rig.service(), workspace_slug="leynos")
        async with (
            opened_store(tmp_path) as store,
            served(create_app(store, config).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as mcp,
            httpx2.AsyncClient(base_url=origin) as http,
        ):

            async def read() -> dict[str, typ.Any]:
                """Use the entry point under test.

                Returns
                -------
                dict
                    The decoded response.
                """
                if entry == "http":
                    reply = await http.get(_ROUTE)
                    assert reply.status_code == 200, reply.text
                    return reply.json()
                result = await mcp.call_tool("studio_lody_catalogues", {})
                assert result.structuredContent, result.content
                return result.structuredContent

            first = await read()
            assert first["refresh"] == {
                "completed": 1,
                "total": 5,
                "retryAfterSeconds": 10,
            }, "The first request returns once one part is safe."
            assert (first["syncedAt"], first["machines"]) == (None, []), (
                "An unfinished snapshot is not published."
            )
            rig.grant(4)
            done = await settled(read)
    assert done["freshness"] in {"cached", "refreshed"}, "The snapshot is current."
    assert done["errorCategory"] is None, "Nothing remains to report."
    assert [item["name"] for item in done["machines"]] == ["a"], "Publish every part."
    assert rig.started == list(RESOURCES), "Each component runs exactly once."
    assert rig.waits == [10.0] * 4, "Spacing holds between all five starts."


@pytest.mark.asyncio
async def test_callers_share_one_refresh_and_keep_the_spacing(
    rig: RefreshRig, service: StudioService
) -> None:
    """Explicit refreshes join the running one instead of adding commands."""
    replies = await asyncio.gather(
        *(_payload(service, refresh=bool(n % 2)) for n in range(8))
    )
    assert {reply["errorCategory"] for reply in replies} == {"deferred"}, (
        "Every caller learns that the refresh waits."
    )
    assert rig.started == ["machine"], "A refresh request cannot skip the spacing."
    rig.grant(4)
    await settled(lambda: _payload(service))
    assert rig.started == list(RESOURCES), "All callers share five commands."


@pytest.mark.asyncio
async def test_the_last_snapshot_stays_until_its_replacement_is_whole(
    rig: RefreshRig, service: StudioService
) -> None:
    """A refresh in progress shows old rows with their own time."""
    first = await _finished(rig, service)
    rig.answer(machine=machine("b"))
    rig.now += 60
    pending = await _payload(service, refresh=True)
    assert pending["machines"][0]["name"] == "a", "New parts stay unpublished."
    assert pending["syncedAt"] == first["syncedAt"], "Old rows keep their time."
    began = pending["refresh"]
    assert (began["completed"], pending["freshness"]) == (1, "stale"), (
        "The response says that a replacement is on its way."
    )
    rig.grant(4)
    second = await settled(lambda: _payload(service))
    assert second["machines"][0]["name"] == "b", "Then publish the whole snapshot."
    assert second["syncedAt"] > first["syncedAt"], "Date it by its own oldest part."


@pytest.mark.asyncio
async def test_a_failed_part_is_read_again_alone(
    rig: RefreshRig, service: StudioService
) -> None:
    """Validated parts survive another component's failure."""
    rig.answer(**{"agent-role": _BROKEN})
    failed = await _finished(rig, service)
    assert (failed["freshness"], failed["errorCategory"]) == ("stale", "protocol"), (
        "A provider failure is not a deferral."
    )
    assert sorted(rig.started) == sorted(RESOURCES), "The others still run once."
    rig.answer(**{"agent-role": _EMPTY})
    rig.now += 61
    done = await _payload(service)
    assert (done["errorCategory"], done["machines"][0]["name"]) == (None, "a"), (
        "One further command completes the snapshot."
    )
    assert rig.started[5:] == ["agent-role"], "Retry only the failed component."


@pytest.mark.asyncio
async def test_an_expired_part_is_read_again(
    rig: RefreshRig, service: StudioService
) -> None:
    """A part older than the snapshot lifetime cannot be published."""
    await _payload(service)
    rig.now += 601
    rig.grant(5)
    await settled(lambda: _payload(service))
    assert rig.started.count("machine") == 2, "Read the obsolete part again."
    assert len(rig.started) == 6, "Keep every other part."


@pytest.mark.asyncio
async def test_a_cooldown_stops_the_refresh_and_keeps_its_parts(
    rig: RefreshRig, service: StudioService
) -> None:
    """A workspace refusal starts nothing for five minutes, even on request."""
    rig.answer(**{"agent-config": _LIMITED})
    await _payload(service)
    rig.grant()
    refusal = await settled(lambda: _payload(service))
    assert refusal["errorCategory"] == "protocol", "Report the refused command."
    rig.answer(**{"agent-config": _EMPTY})
    rig.now += 60
    refused = await _payload(service, refresh=True)
    assert refused["refresh"]["retryAfterSeconds"] == 240, "Name the cooldown's end."
    assert len(rig.started) == 2, "An explicit refresh cannot bypass a cooldown."
    rig.now += 240
    # Recovery spaces starts by a minute, and each wait looks again after ten
    # seconds in case another worker released its slot early.
    rig.grant(40)
    done = await settled(lambda: _payload(service))
    assert done["errorCategory"] is None, "Resume once the cooldown ends."
    assert rig.started.count("machine") == 1, "The first part was still current."


@pytest.mark.asyncio
async def test_restart_and_cancellation_keep_the_last_snapshot(
    rig: RefreshRig, service: StudioService
) -> None:
    """Closing during a refresh loses unpublished parts, never the snapshot."""
    first = await _finished(rig, service)
    rig.now += 700
    await _payload(service)
    await service.close()
    started = len(rig.started)
    restarted = rig.service()
    await restarted.initialize()
    try:
        after = await _payload(restarted)
        assert after["machines"] == first["machines"], "Rows survive a restart."
        assert after["syncedAt"] == first["syncedAt"], "So does their time."
        assert after["errorCategory"] == "deferred", "A new refresh has to wait."
        assert len(rig.started) == started, "A restart cannot skip the spacing."
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_a_foreign_part_is_never_published(
    rig: RefreshRig, service: StudioService
) -> None:
    """An answer for another workspace fails like any malformed one."""
    rig.answer(machine=machine("theirs", workspace="ws-2"))
    done = await _finished(rig, service)
    assert (done["machines"], done["errorCategory"]) == ([], "protocol"), (
        "Reject the other workspace's machine."
    )
