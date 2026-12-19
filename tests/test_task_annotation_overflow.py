"""Check saturated annotation SSE queues reset, stop, and unsubscribe."""

import asyncio
import typing as typ

import pytest
from task_annotation_support import open_annotation_stream, publish_annotation

from ishiban.annotation_sse import MAX_SUBSCRIBER_QUEUE, AnnotationBroadcaster

if typ.TYPE_CHECKING:
    import pathlib


def test_saturated_subscriber_queue_is_drained_to_reset_sentinel() -> None:
    """Overflow drains buffered payloads and leaves only the reset sentinel."""
    broadcaster = AnnotationBroadcaster()
    queue = broadcaster.register()
    for index in range(MAX_SUBSCRIBER_QUEUE):
        publish_annotation(broadcaster, note=f"Private {index}")
    assert queue.qsize() == MAX_SUBSCRIBER_QUEUE, (
        "The subscriber queue must fill to its bounded capacity before overflow."
    )
    publish_annotation(broadcaster, note="Private overflow")
    assert queue.qsize() == 1, (
        "Overflow must discard stale payloads before the sentinel."
    )
    assert queue.get_nowait() is None, "The drained queue must hold only None."
    assert queue.empty(), "No stale annotation payload may remain after overflow."
    broadcaster.unregister(queue)


@pytest.mark.asyncio
async def test_overflow_emits_one_reset_then_stops_and_unregisters(
    tmp_path: pathlib.Path,
) -> None:
    """A saturated live stream ends with one reset event and no stale annotations."""
    store, broadcaster, stream = await open_annotation_stream(
        tmp_path, filename="overflow.sqlite3", workspace_id="ws-overflow"
    )
    try:
        baseline = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert baseline.event == "annotation_baseline", (
            "The stream must establish its baseline before overflow."
        )
        for index in range(MAX_SUBSCRIBER_QUEUE + 1):
            publish_annotation(broadcaster, note=f"Private overflow {index}")
        reset = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert reset.event == "reset_required", (
            "Overflow must emit one reset_required event."
        )
        payload = typ.cast("dict[str, object]", reset.json)
        assert payload["reason"] == "annotation_overflow", (
            "The reset must identify annotation overflow."
        )
        assert payload["workspaceId"] == store.workspace_id, (
            "The reset must be scoped to the store workspace."
        )
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), timeout=1.0)
        assert not broadcaster._subscribers, (
            "The stopped stream must unsubscribe from the broadcaster."
        )
    finally:
        await stream.aclose()
        await store.close()
