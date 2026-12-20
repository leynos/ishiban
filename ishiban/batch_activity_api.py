"""Stream bounded activity results as newline-delimited JSON.

Use activity_resolution to reuse sidecar evidence and SessionReads to query
each remaining member through its recorded owner.
"""

import dataclasses as dc
import typing as typ

import msgspec
from sqlalchemy.exc import OperationalError

from ishiban.activity_resolution import (
    MissingSessionError,
    restore_cached_activities,
)
from ishiban.bounded_batch import MAX_FRAME_BYTES as MAX_ACTIVITY_FRAME_BYTES
from ishiban.bounded_batch import completed_results, prepare_batch, start_results
from ishiban.public_projection import public_session
from ishiban.session_read_diagnostics import batch_projection_failure
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from falcon import asgi

    from ishiban.activity_resolution import ActivityResolver


@dc.dataclass(frozen=True, slots=True)
class BatchSessionActivityResource:
    """Resolve a small session set and stream each completed result promptly."""

    resolver: ActivityResolver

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
        cached, immediate_ids, pending_ids = await self._prepare_batch(session_ids)
        tasks = start_results(pending_ids, self._resolve_one)
        try:
            for session_id, projection in cached:
                yield _encode_frame(self.resolver.workspace_id, session_id, projection)
            for session_id in immediate_ids:
                yield _encode_frame(self.resolver.workspace_id, session_id, None)
            async for session_id, projection in completed_results(tasks):
                yield _encode_frame(self.resolver.workspace_id, session_id, projection)
        finally:
            await cancel_and_reap(tasks)

    async def _prepare_batch(
        self, session_ids: list[str]
    ) -> tuple[list[tuple[str, dict[str, object]]], list[str], list[str]]:
        """Separate cached hits, known/missing rows, and fresh lookup candidates.

        Returns
        -------
        tuple[list[tuple[str, dict[str, object]]], list[str], list[str]]
            Cached frames, immediate null frames, and pending observer identities.
        """
        unknown = await self._unknown_projections(session_ids)
        restored = await restore_cached_activities(
            self.resolver.restore, list(unknown.values())
        )
        cached = [
            (session_id, projection)
            for session_id, projection in zip(unknown, restored, strict=True)
            if projection is not None
        ]
        cached_ids = {session_id for session_id, _ in cached}
        immediate_ids = [
            session_id for session_id in session_ids if session_id not in unknown
        ]
        pending_ids = [
            session_id
            for session_id in session_ids
            if session_id in unknown and session_id not in cached_ids
        ]
        return cached, immediate_ids, pending_ids

    async def _resolve_one(
        self, session_id: str
    ) -> tuple[str, dict[str, object] | None]:
        """Contain missing identities and operational storage failures per member.

        Returns
        -------
        tuple[str, dict[str, object] or None]
            The input identity and its optional lazy projection.
        """
        try:
            outcome = await self.resolver.resolve_and_remember_activity(session_id)
        except MissingSessionError:
            return session_id, None
        except (OperationalError, StorageUnavailableError) as error:
            batch_projection_failure(self.resolver.workspace_id, session_id, error)
            return session_id, None
        return session_id, outcome.projection

    async def _unknown_projections(
        self, session_ids: list[str]
    ) -> dict[str, dict[str, object]]:
        """Select unknown records while isolating failures during preparation.

        Returns
        -------
        dict[str, dict[str, object]]
            For example, a busy projection gets an immediate null frame while
            its siblings remain eligible for cache hits or live reads.
        """
        unknown = {}
        for session_id in session_ids:
            try:
                projection = await self.resolver.activity.queries.projection(session_id)
            except StorageUnavailableError as error:
                batch_projection_failure(self.resolver.workspace_id, session_id, error)
                continue
            if projection is not None and projection.get("state") == "unknown":
                unknown[session_id] = projection
        return unknown


def _encode_frame(
    workspace_id: str, session_id: str, projection: dict[str, object] | None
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
            "session": public_session(projection) if projection is not None else None,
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
