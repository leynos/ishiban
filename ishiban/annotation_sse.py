"""In-process SSE serialization, fan-out and queue helpers for annotations.

For example, one committed annotation change is serialized into the public SSE
envelope, fanned out to every active task stream, and buffered in bounded
subscriber queues that reset on overflow. Write coordination and HTTP response
envelopes remain outside this SSE transport boundary.
"""

import asyncio
import contextlib
import logging

MAX_SUBSCRIBER_QUEUE = 64
MAX_DIAGNOSTIC_COUNT = 2_147_483_647
_LOGGER = logging.getLogger(__name__)


class TaskAnnotationDiagnostics:
    """Own saturating fixed-label counters for annotation runtime outcomes."""

    def __init__(self) -> None:
        """Start one annotation diagnostics recorder at zero."""
        self._capacity_rejected = 0
        self._broadcast_overflow_reset = 0

    def record_capacity_rejected(self) -> None:
        """Saturate the capacity-rejection counter."""
        self._capacity_rejected = min(MAX_DIAGNOSTIC_COUNT, self._capacity_rejected + 1)

    def record_broadcast_overflow_reset(self) -> None:
        """Saturate the broadcast-overflow-reset counter."""
        self._broadcast_overflow_reset = min(
            MAX_DIAGNOSTIC_COUNT, self._broadcast_overflow_reset + 1
        )

    def snapshot(self) -> dict[str, int]:
        """Return a fixed-label snapshot of annotation outcome counters.

        Returns
        -------
        dict of str to int
            Saturating counts for capacity rejection and broadcast overflow.
        """
        return {
            "task_annotation_api.capacity_rejected": self._capacity_rejected,
            "task_annotation_api.broadcast_overflow_reset": (
                self._broadcast_overflow_reset
            ),
        }


class AnnotationBroadcaster:
    """Serialize and fan out committed task-annotation changes over SSE.

    For example, editing a task note in one browser tab immediately notifies
    other tabs while keeping per-subscriber memory strictly bounded.
    """

    def __init__(self, diagnostics: TaskAnnotationDiagnostics | None = None) -> None:
        """Start with no active SSE subscribers and an owned diagnostics recorder."""
        self.diagnostics = (
            diagnostics if diagnostics is not None else TaskAnnotationDiagnostics()
        )
        self._subscribers: set[asyncio.Queue[dict[str, object] | None]] = set()

    def register(self) -> asyncio.Queue[dict[str, object] | None]:
        """Register one bounded subscriber queue for an active SSE stream.

        Returns
        -------
        asyncio.Queue[dict[str, object] | None]
            Queue receiving annotation update payloads, or ``None`` on overflow.
        """
        queue: asyncio.Queue[dict[str, object] | None] = asyncio.Queue(
            maxsize=MAX_SUBSCRIBER_QUEUE
        )
        self._subscribers.add(queue)
        return queue

    def unregister(self, queue: asyncio.Queue[dict[str, object] | None]) -> None:
        """Remove a closed SSE stream's queue and drop buffered payloads."""
        self._subscribers.discard(queue)
        drain_annotations(queue)

    def publish_committed(
        self,
        *,
        workspace_id: str,
        task_id: str,
        annotation: dict[str, object] | None,
        revision: int,
    ) -> None:
        """Serialize and broadcast one committed annotation change.

        For example, a saved note fans out to live tabs while slow queues reset
        instead of blocking the writer.
        """
        payload: dict[str, object] = {
            "workspaceId": workspace_id,
            "taskId": task_id,
            "annotation": annotation,
            "revision": revision,
        }
        self._broadcast(payload)

    def _broadcast(self, payload: dict[str, object]) -> None:
        """Broadcast one serialized payload without blocking slow subscribers."""
        overflow_count = 0
        for queue in tuple(self._subscribers):
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                self._signal_reset(queue)
                overflow_count += 1
        if overflow_count:
            self.diagnostics.record_broadcast_overflow_reset()
            _LOGGER.warning(
                "task_annotation_broadcast_overflow "
                "subscribers=%d overflowed=%d queue_max=%d",
                len(self._subscribers),
                overflow_count,
                MAX_SUBSCRIBER_QUEUE,
            )

    @staticmethod
    def _signal_reset(queue: asyncio.Queue[dict[str, object] | None]) -> None:
        """Drain a saturated subscriber queue and enqueue one reset sentinel."""
        while not queue.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(None)


def drain_annotations(
    annotation_queue: asyncio.Queue[dict[str, object] | None] | None,
) -> tuple[list[dict[str, object]], bool]:
    """Drain queued annotation payloads without blocking journal replay.

    Returns
    -------
    tuple[list[dict[str, object]], bool]
        Queued annotation payloads and whether an overflow reset was requested.
    """
    if annotation_queue is None:
        return [], False
    events: list[dict[str, object]] = []
    while True:
        try:
            item = annotation_queue.get_nowait()
        except asyncio.QueueEmpty:
            return events, False
        if item is None:
            return events, True
        events.append(item)


async def wait_for_annotation_or_poll(
    annotation_queue: asyncio.Queue[dict[str, object] | None],
) -> tuple[bool, dict[str, object] | None]:
    """Wait one poll interval or wake immediately on an annotation broadcast.

    Returns
    -------
    tuple[bool, dict[str, object] | None]
        Whether a queue item arrived, and that payload or ``None`` on overflow.
    """
    try:
        async with asyncio.timeout(0.25):
            payload = await annotation_queue.get()
    except TimeoutError:
        return False, None
    return True, payload
