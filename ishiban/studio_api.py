"""Read-only Falcon ASGI resources for Ishiban Issue-to-Prompt Studio.

Exposes only ``GET`` handlers under ``/api/v1/studio/*``; mutating methods such
as ``POST`` are rejected automatically by Falcon with HTTP 405 Method Not
Allowed, preserving Ishiban's read-only boundary (``GAP-005``).
"""

import dataclasses as dc
import typing as typ
from http import HTTPStatus

import falcon

from ishiban.protocol import ProtocolError
from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.studio_roadmap_selection import parse_roadmap_selectors
from ishiban.studio_service import IssueQueryFilters, StudioResponse

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.studio_responses import StudioResult
    from ishiban.studio_service import StudioService

__all__ = [
    "StudioIssueDetailResource",
    "StudioIssuesResource",
    "StudioLodyCataloguesResource",
    "StudioOpenPullRequestsResource",
    "StudioRepositoriesResource",
    "StudioRoadmapResource",
    "mount_studio",
]

_STATUS = {
    "found": HTTPStatus.OK,
    "absent": HTTPStatus.NOT_FOUND,
    "unavailable": HTTPStatus.SERVICE_UNAVAILABLE,
}
_REFRESH_TRUTHY = frozenset({"1", "true", "yes"})
# An unlinked repository looks absent, so the page cannot probe for its existence.
_ROADMAP_RESULTS: dict[str, StudioResult] = {
    "found": "found",
    "missing": "absent",
    "unlinked": "absent",
    "unavailable": "unavailable",
}


def _wants_refresh(req: asgi.Request) -> bool:
    """Return whether ``?refresh=1`` (or ``true``) was requested.

    Returns
    -------
    bool
        ``True`` when the caller explicitly requested a cache revalidation.
    """
    raw = req.get_param("refresh")
    return raw is not None and raw.strip().lower() in _REFRESH_TRUTHY


def _apply_response(resp: asgi.Response, result: StudioResponse) -> None:
    """Write a :class:`StudioResponse` onto a Falcon ASGI response."""
    resp.status = _STATUS[result.result]
    resp.media = result.payload


@dc.dataclass(frozen=True, slots=True)
class _StudioResource:
    """All routes share the API worker's read-through service."""

    _service: StudioService


class StudioRepositoriesResource(_StudioResource):
    """Serve workspace-linked repositories with GitHub App access states."""

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Return cached or refreshed Studio repositories."""
        result = await self._service.get_repositories(force_refresh=_wants_refresh(req))
        _apply_response(resp, result)


class StudioIssuesResource(_StudioResource):
    """Serve open GitHub issues for one or all cached Studio repositories."""

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Return filtered cached or refreshed open GitHub issues.

        Raises
        ------
        falcon.HTTPBadRequest
            If ``repo`` is supplied but is not a valid ``owner/name`` slug.
        """
        repo = req.get_param("repo")
        filters = IssueQueryFilters(
            label=req.get_param("label"),
            query=req.get_param("q"),
        )
        try:
            result = await self._service.get_issues(
                repository=repo,
                filters=filters,
                force_refresh=_wants_refresh(req),
            )
        except ProtocolError as error:
            raise falcon.HTTPBadRequest(description=str(error)) from error
        _apply_response(resp, result)


class StudioOpenPullRequestsResource(_StudioResource):
    """Serve a bounded, dated list of open same-repository PR heads."""

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Return eligible bases, or a redacted unavailable result.

        Raises
        ------
        falcon.HTTPBadRequest
            If ``repo`` is absent or malformed.
        """
        repo = req.get_param("repo")
        if not repo:
            raise falcon.HTTPBadRequest(description="'repo' is required.")
        try:
            result = await self._service.get_open_pull_requests(
                repo, force_refresh=_wants_refresh(req)
            )
        except ProtocolError as error:
            raise falcon.HTTPBadRequest(description=str(error)) from error
        _apply_response(resp, result)


class StudioIssueDetailResource(_StudioResource):
    """Serve one GitHub issue's comments and extracted CodeRabbit prompt."""

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Return one hydrated issue detail payload.

        Raises
        ------
        falcon.HTTPBadRequest
            If ``repo`` is invalid or ``number`` is not a positive integer.
        """
        repo = req.get_param("repo")
        number = req.get_param_as_int("number", min_value=1)
        if not repo or number is None:
            raise falcon.HTTPBadRequest(
                description="'repo' and positive 'number' are required."
            )
        try:
            result = await self._service.get_issue_detail(
                repo,
                number,
                force_refresh=_wants_refresh(req),
            )
        except ProtocolError as error:
            raise falcon.HTTPBadRequest(description=str(error)) from error
        _apply_response(resp, result)


class StudioLodyCataloguesResource(_StudioResource):
    """Serve cached Lody machines, agent configs, roles, projects, and MCPs."""

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Return cached or refreshed Lody dispatch catalogues."""
        result = await self._service.get_lody_catalogues(
            force_refresh=_wants_refresh(req)
        )
        _apply_response(resp, result)


def _roadmap_selectors(req: asgi.Request) -> tuple[str | None, RoadmapRevision]:
    """Validate the optional task number and revision before any read.

    Returns
    -------
    tuple[str or None, RoadmapRevision]
        For example, ``(None, RoadmapRevision.HEAD)`` when the query names neither.

    Raises
    ------
    falcon.HTTPBadRequest
        For a malformed task number or an unknown revision.
    """
    plan = req.get_param("plan")
    try:
        requested = req.get_param("revision", default=RoadmapRevision.HEAD)
        return parse_roadmap_selectors(plan, requested)
    except ValueError as error:
        raise falcon.HTTPBadRequest(description=str(error)) from error


class _PlanResource(_StudioResource):
    """Handle a validated plan selector on the existing roadmap URL."""

    async def serve(self, repo: str, plan: str, resp: asgi.Response) -> None:
        """Render one task's plan, for example the document for task 1.2.3."""
        result = await self._service.get_execplan(repo, plan)
        _apply_response(resp, result)


class StudioRoadmapResource(_StudioResource):
    """Serve the default branch roadmap for one linked repository."""

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Read a roadmap, for example with ?repo=leynos/mapsplice.

        Adding ``plan=1.2.3`` finds that task's ExecPlan instead.

        Raises
        ------
        falcon.HTTPBadRequest
            For a missing or invalid repository.
        """
        plan, revision = _roadmap_selectors(req)
        repo = req.get_param("repo") or ""
        resp.set_header("Cache-Control", "no-store")
        try:
            if plan is not None:
                await _PlanResource(self._service).serve(repo, plan, resp)
                return
            result = await self._roadmap(
                repo, revision, should_refresh=_wants_refresh(req)
            )
        except ProtocolError as error:
            raise falcon.HTTPBadRequest(description=str(error)) from error
        _apply_response(resp, result)

    async def _roadmap(
        self, repo: str, revision: RoadmapRevision, *, should_refresh: bool
    ) -> StudioResponse:
        """Read one revision of the document and choose its HTTP status.

        Returns
        -------
        StudioResponse
            The document, or an empty body with an error status.
        """
        read = await self._service.get_roadmap(
            repo, refresh=should_refresh, revision=revision
        )
        return StudioResponse(read.document, _ROADMAP_RESULTS[read.status])


def mount_studio(app: asgi.App, service: StudioService) -> None:
    """Register every Studio route against one service owned by the caller.

    For example, ``mount_studio(app, service)`` serves
    ``/api/v1/studio/issues``. The caller closes the service at shutdown.
    """
    app.add_route("/api/v1/studio/repositories", StudioRepositoriesResource(service))
    app.add_route("/api/v1/studio/issues", StudioIssuesResource(service))
    app.add_route(
        "/api/v1/studio/pull-requests", StudioOpenPullRequestsResource(service)
    )
    app.add_route("/api/v1/studio/issue", StudioIssueDetailResource(service))
    app.add_route(
        "/api/v1/studio/lody-catalogues", StudioLodyCataloguesResource(service)
    )
    app.add_route("/api/v1/studio/roadmap", StudioRoadmapResource(service))
