"""Replay committed Falcon events in the browser against a fresh snapshot."""

import asyncio
import contextlib as ctx
import json
import typing as typ

import msgspec
import pytest
from bun_test_capture import capture_bun_test_output
from falcon import testing
from storage_support import EventOptions, envelope, observed_session, opened_store
from test_board_queries import _PRIVATE_WORKSPACE, _SOURCE, _configured, _family
from test_storage_catalogue import entry

from ishiban.api import EventsResource, create_app
from ishiban.board_presentation import BoardPresentation
from ishiban.board_queries import BoardQueries
from ishiban.lody_links import is_native_linkable

# Exercise both ordinary discovery and a pair ordered differently in UTF-16.
_DISCOVERIES = ("z", "a", "\U00010000", "\ue000")

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


async def _capture_events(store: Store, after: int) -> list[dict[str, object]]:
    """Record Falcon frame bodies and their independent SSE identifiers.

    Returns
    -------
    list
        For example, both observations can share a sequence across providers.
    """
    board = BoardPresentation(
        BoardQueries(
            store.workspace_id, store.registry, _configured(), is_native_linkable
        )
    )
    events = EventsResource(store, board=board)
    result: list[dict[str, object]] = []
    async with asyncio.timeout(5), ctx.aclosing(events.tail(after)) as stream:
        for _ in await store.events(after):
            frame = await anext(stream)
            result.append({
                "name": frame.event,
                "lastEventId": frame.event_id,
                "data": json.dumps(frame.json),
            })
    return result


@pytest.mark.asyncio
async def test_browser_converges_after_mixed_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A peer outage interleaved with healthy observations retains both owners."""
    async with opened_store(tmp_path) as store:
        _, _, generation = await _family(store)
        peer = store.journal(_SOURCE, upstream_workspace=_PRIVATE_WORKSPACE)
        async with testing.ASGIConductor(
            create_app(store, sources=_configured())
        ) as api:
            initial = (await api.simulate_get("/api/v1/snapshot")).json
            await peer.health("disconnected", generation, _PRIVATE_WORKSPACE)
            update = envelope(1, options=EventOptions(session=observed_session()))
            await store.ingest(update, initial["collector"]["generation"])
            generation = await peer.begin_generation()
            await peer.health("following", generation)
            await peer.ingest(
                msgspec.structs.replace(update, workspace_id=_PRIVATE_WORKSPACE),
                generation,
            )
            for session_id in _DISCOVERIES:
                await store.catalogue(
                    msgspec.structs.replace(entry(), session_id=session_id),
                    initial["collector"]["generation"],
                )
            events = await _capture_events(store, initial["cursor"])
            final = (await api.simulate_get("/api/v1/snapshot")).json
    lifecycle = ["source", "observation", "source", "source", "observation"]
    lifecycle.extend(["observation"] * len(_DISCOVERIES))
    assert [frame["name"] for frame in events] == lifecycle, (
        "Both observers and catalogue discoveries must share one replay."
    )
    capture = tmp_path / "replay.json"
    capture.write_text(
        json.dumps({"initial": initial, "events": events, "final": final}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ISHIBAN_BOARD_REPLAY", str(capture))
    result = await capture_bun_test_output(
        tmp_path,
        test_file="tests/board-replay-convergence.test.ts",
        variable="ISHIBAN_BOARD_RESULT",
    )
    assert int(result) == final["cursor"], "The browser must reach the fresh cursor."
