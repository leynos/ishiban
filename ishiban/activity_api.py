"""Adapt single-session activity requests to Falcon.

SessionActivityResource delegates to ActivityResolver.resolve_and_remember_activity
using SessionReads and maps MissingSessionError to HTTP 404.
"""

import dataclasses as dc
import typing as typ

import falcon

from ishiban import activity_resolution
from ishiban.activity_sidecar import activity_resolver
from ishiban.batch_activity_api import BatchSessionActivityResource
from ishiban.public_projection import public_session
from ishiban.session_identity import is_safe_session_id
from ishiban.storage.session_queries import projection_row

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store


def mount_activity(app: asgi.App, store: Store, readers: SessionReads) -> None:
    """Bind activity reads and sidecar writes once for all HTTP routes.

    For example, both GET aliases use the same workspace as the batch route.
    """
    resolver = activity_resolver(store, readers)
    resource = SessionActivityResource(resolver)
    app.add_route("/api/v1/sessions/{session_id}/activity", resource)
    app.add_route("/api/v1/session-activity", resource)
    app.add_route("/api/v1/sessions/activity", BatchSessionActivityResource(resolver))


@dc.dataclass(frozen=True, slots=True)
class SessionActivityResource:
    """Read one current projection and optionally enrich unknown activity."""

    resolver: activity_resolution.ActivityResolver

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Query stored activity and save fresh owner evidence to the sidecar.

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
            outcome = await self.resolver.resolve_and_remember_activity(
                session_id,
                options=activity_resolution.ActivityResolutionOptions(
                    include_known=req.get_param_as_bool("includeKnown") is True
                ),
            )
        except activity_resolution.MissingSessionError as exc:
            raise falcon.HTTPNotFound from exc
        projection = outcome.projection
        resp.media = {
            "workspaceId": self.resolver.workspace_id,
            "session": public_session(projection_row(projection))
            if projection is not None
            else None,
        }
