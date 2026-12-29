"""Stream bounded activity results as newline-delimited JSON.

Use activity_resolution to reuse sidecar evidence and SessionReads to query
each remaining member through its recorded owner.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.bounded_batch import completed_results, prepare_batch, start_results
from ishiban.session_inspection import (
    MAX_ACTIVITY_FRAME_BYTES,
    activity_frame,
    resolve_activity_member,
)
from ishiban.session_read_diagnostics import batch_projection_failure
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from falcon import asgi

    from ishiban.activity_resolution import ActivityResolver
    from ishiban.storage.session_queries import CapturedProjection

__all__ = ["MAX_ACTIVITY_FRAME_BYTES", "BatchSessionActivityResource"]


@dc.dataclass(frozen=True, slots=True)
class BatchSessionActivityResource:
    """Resolve a small session set and stream each completed result promptly."""

    resolver: ActivityResolver[CapturedProjection]

    async def on_post(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Validate a bounded JSON list and open its NDJSON response stream.

        For example, ``{"sessionIds": ["s1", "s2"]}`` produces two frames.

        """
        session_ids = await prepare_batch(
            req,
            resp,
            lambda session_id: len(
                _encode_frame(self.resolver.workspace_id, session_id, None)
            ),
            error_message="An activity result identity exceeds the frame limit.",
        )
        resp.stream = self._stream_results(session_ids)

    async def _stream_results(
        self, session_ids: list[str]
    ) -> cabc.AsyncGenerator[bytes]:
        """Yield cache hits before starting or awaiting fresh activity reads.

        For example, a cached result is emitted before any slower Lody lookup.

        Yields
        ------
        bytes
            One compact JSON object and newline for each unique session ID.
        """
        batch = await self.resolver.prepare_batch(session_ids)
        workspace = self.resolver.workspace_id
        for session_id, error in batch.failed.items():
            batch_projection_failure(workspace, session_id, error)
        tasks = start_results(batch.pending, self._resolve_one)
        try:
            for session_id, projection in batch.cached:
                yield _encode_frame(workspace, session_id, projection)
            for session_id in (*batch.immediate, *batch.failed):
                yield _encode_frame(workspace, session_id, None)
            async for session_id, projection in completed_results(tasks):
                yield _encode_frame(workspace, session_id, projection)
        finally:
            await cancel_and_reap(tasks)

    async def _resolve_one(
        self, session_id: str
    ) -> tuple[str, CapturedProjection | None]:
        """Contain missing identities and operational storage failures per member.

        Returns
        -------
        tuple[str, CapturedProjection or None]
            The input identity and its optional lazy projection.
        """
        return await resolve_activity_member(self.resolver, session_id)


def _encode_frame(
    workspace_id: str, session_id: str, projection: CapturedProjection | None
) -> bytes:
    """Encode one stable event-loop result as a newline-delimited frame.

    Returns
    -------
    bytes
        The compact JSON object followed by exactly one newline.
    """
    return (
        msgspec.json.encode(activity_frame(workspace_id, session_id, projection))
        + b"\n"
    )
