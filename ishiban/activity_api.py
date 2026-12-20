"""Adapt single-session activity requests to Falcon.

SessionActivityResource delegates to activity_resolution.resolve_and_remember_activity
using SessionReads and maps MissingSessionError to HTTP 404.
"""

import typing as typ

import falcon

from ishiban import activity_resolution
from ishiban.public_projection import public_session
from ishiban.session_identity import is_safe_session_id

if typ.TYPE_CHECKING:
    from falcon import asgi


class SessionActivityResource(activity_resolution.ActivityResolver):
    """Read one current projection and optionally enrich unknown activity."""

    __slots__ = ()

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
            outcome = await self.resolve(
                session_id, include_known=req.get_param_as_bool("includeKnown") is True
            )
        except activity_resolution.MissingSessionError as exc:
            raise falcon.HTTPNotFound from exc
        projection = outcome.projection
        resp.media = {
            "workspaceId": self.store.workspace_id,
            "session": public_session(projection) if projection is not None else None,
        }
