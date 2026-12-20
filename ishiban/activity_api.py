"""Adapt single-session activity requests to Falcon.

SessionActivityResource delegates to activity_resolution.resolve_and_remember_activity
using SessionReads and maps MissingSessionError to HTTP 404.
"""

import dataclasses as dc
import typing as typ

import falcon

from ishiban.activity_resolution import (
    ActivityResolutionOptions,
    MissingSessionError,
    resolve_and_remember_activity,
)
from ishiban.public_projection import public_session
from ishiban.session_identity import is_safe_session_id

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.session_reads import SessionReads


@dc.dataclass(frozen=True, slots=True)
class SessionActivityResource:
    """Read one current projection and optionally enrich unknown activity."""

    activity: SessionReads

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Resolve a known session without fabricating durable evidence.

        For example, a metadata-only CLI result leaves the session unresolved.

        Raises
        ------
        falcon.HTTPBadRequest
            If either route supplies no bounded raw session ID.
        falcon.HTTPNotFound
            If the current workspace has no matching projection.
        """
        is_query_request = session_id is None
        if is_query_request:
            session_id = req.get_param("sessionId")
        if session_id is None or not is_safe_session_id(session_id):
            message = (
                "A bounded sessionId query parameter is required."
                if is_query_request
                else "A bounded session ID is required."
            )
            raise falcon.HTTPBadRequest(description=message)
        try:
            outcome = await resolve_and_remember_activity(
                self.activity.store,
                self.activity,
                session_id,
                options=ActivityResolutionOptions(
                    include_known=req.get_param_as_bool("includeKnown") is True
                ),
            )
        except MissingSessionError as exc:
            raise falcon.HTTPNotFound from exc
        projection = outcome.projection
        resp.media = {
            "workspaceId": self.activity.store.workspace_id,
            "session": public_session(projection) if projection is not None else None,
        }
