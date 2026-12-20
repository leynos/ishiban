"""Stream bounded activity results as newline-delimited JSON.

Use activity_resolution to reuse sidecar evidence and SessionReads to query
each remaining member through its recorded owner.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.activity_resolution import MissingSessionError
from ishiban.bounded_batch import MAX_FRAME_BYTES as MAX_ACTIVITY_FRAME_BYTES
from ishiban.bounded_batch import completed_results, prepare_batch, start_results
from ishiban.domain import StorageUnavailableError
from ishiban.public_projection import public_session
from ishiban.session_read_diagnostics import batch_projection_failure
from ishiban.storage.session_queries import projection_row
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from falcon import asgi

    from ishiban.activity_resolution import ActivityResolver
    from ishiban.storage.session_queries import CapturedProjection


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
                _oversize_frame(self.resolver.workspace_id, session_id)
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
        try:
            outcome = await self.resolver.resolve_and_remember_activity(session_id)
        except MissingSessionError:
            return session_id, None
        except StorageUnavailableError as error:
            batch_projection_failure(self.resolver.workspace_id, session_id, error)
            return session_id, None
        return session_id, outcome.projection


def _encode_frame(
    workspace_id: str, session_id: str, projection: CapturedProjection | None
) -> bytes:
    """Encode one stable event-loop result as a newline-delimited frame.

    Returns
    -------
    bytes
        The compact JSON object followed by exactly one newline.
    """
    frame = (
        msgspec.json.encode({
            "workspaceId": workspace_id,
            "sessionId": session_id,
            "session": public_session(projection_row(projection))
            if projection is not None
            else None,
        })
        + b"\n"
    )
    if len(frame) <= MAX_ACTIVITY_FRAME_BYTES:
        return frame
    return _oversize_frame(workspace_id, session_id)


def _oversize_frame(workspace_id: str, session_id: str) -> bytes:
    """Identify one oversized member without serializing its private facts.

    Returns
    -------
    bytes
        A typed NDJSON marker with no ``session`` field for legacy decoders.
    """
    return (
        msgspec.json.encode({
            "workspaceId": workspace_id,
            "sessionId": session_id,
            "outcome": "response_too_large",
        })
        + b"\n"
    )
