"""Adapt single-session activity requests to Falcon.

SessionActivityResource delegates to ActivityResolver.resolve_and_remember_activity
using SessionReads. Missing sessions yield HTTP 404 and storage faults HTTP 503.
"""

import dataclasses as dc
import typing as typ

import falcon

from ishiban import activity_resolution, session_read_diagnostics
from ishiban.activity_sidecar import activity_resolver
from ishiban.batch_activity_api import BatchSessionActivityResource
from ishiban.domain import StorageUnavailableError
from ishiban.public_projection import public_session
from ishiban.session_identity import is_safe_session_id
from ishiban.storage import session_queries

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store


def mount_activity(
    app: asgi.App, store: Store, readers: SessionReads
) -> activity_resolution.ActivityResolver[session_queries.CapturedProjection]:
    """Bind activity reads and sidecar writes once for all HTTP routes.

    For example, both GET aliases use the same workspace as the batch route.
    Return the bound resolver so other driving adapters can share its cache,
    owner reads and guarded writes without constructing a parallel binding.

    Returns
    -------
    ActivityResolver[CapturedProjection]
        The same resolver installed into all three HTTP routes.
    """
    resolver = activity_resolver(store, readers)
    resource = SessionActivityResource(resolver)
    app.add_route("/api/v1/sessions/{session_id}/activity", resource)
    app.add_route("/api/v1/session-activity", resource)
    app.add_route("/api/v1/sessions/activity", BatchSessionActivityResource(resolver))
    return resolver


def _activity_session_id(req: asgi.Request, session_id: str | None) -> str:
    """Validate the ID from the selected GET alias.

    Returns
    -------
    str
        For example, a path ID takes precedence over a query parameter.

    Raises
    ------
    falcon.HTTPBadRequest
        If the selected route supplies no bounded raw session ID.
    """
    if session_id is None:
        session_id = req.get_param("sessionId")
        message = "A bounded sessionId query parameter is required."
    else:
        message = "A bounded session ID is required."
    if session_id is None or not is_safe_session_id(session_id):
        raise falcon.HTTPBadRequest(description=message)
    return session_id


@dc.dataclass(frozen=True, slots=True)
class SessionActivityResource:
    """Read one current projection and optionally enrich unknown activity."""

    resolver: activity_resolution.ActivityResolver[session_queries.CapturedProjection]

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Query stored activity and save fresh owner evidence to the sidecar.

        For example, a metadata-only CLI result leaves the session unresolved.

        Raises
        ------
        falcon.HTTPNotFound
            If the current workspace has no matching projection.
        falcon.HTTPServiceUnavailable
            If the projection lookup, sidecar restore or save fails.
        """
        session_id = _activity_session_id(req, session_id)
        try:
            outcome = await self.resolver.resolve_and_remember_activity(
                session_id,
                options=activity_resolution.ActivityResolutionOptions(
                    include_known=req.get_param_as_bool("includeKnown") is True
                ),
            )
        except activity_resolution.MissingSessionError as exc:
            raise falcon.HTTPNotFound from exc
        except StorageUnavailableError as exc:
            session_read_diagnostics.activity_failure(
                self.resolver.workspace_id, session_id, exc
            )
            raise falcon.HTTPServiceUnavailable(
                description="Session activity storage is unavailable."
            ) from exc
        projection = outcome.projection
        resp.media = {
            "workspaceId": self.resolver.workspace_id,
            "session": public_session(session_queries.projection_row(projection))
            if projection is not None
            else None,
        }
