"""Falcon read API, bounded journal replay and task-annotation routes.

``create_app`` mounts ``TaskAnnotationsResource`` and shares one annotation
stream with ``EventsResource`` so annotation events join SSE journal replay
without advancing the cursor.
"""

import asyncio
import dataclasses as dc
import os
import typing as typ

import falcon
from falcon import asgi

from ishiban.activity_api import mount_activity
from ishiban.agent_evidence import LocalAgentEvidence, agent_reader
from ishiban.annotation_sse import drain_annotations, wait_for_annotation_or_poll
from ishiban.api_readers import ApiReaders
from ishiban.api_routes import (
    AppConfig,
    Lifecycle,
    build_default_studio_service,
    default_cookie_secret,
    resolve_app_config,
)
from ishiban.board_api import (
    DashboardDumpResource,
    SessionResource,
    SnapshotResource,
    report_owner_failure,
)
from ishiban.board_presentation import BoardPresentation
from ishiban.board_queries import BoardQueries
from ishiban.board_views import ReplayUnavailableError, replay
from ishiban.detail_pagination import parse_event_id
from ishiban.event_log_api import EventLogResource
from ishiban.github_app_lookup import AppPullRequestLookup
from ishiban.health_api import HealthResource
from ishiban.inspector_api import (
    AgentDetailsResource,
    PullRequestDetailsResource,
)
from ishiban.interface_state import InterfaceStateCookies, InterfaceStateResource
from ishiban.lazy_activity import LazyActivity
from ishiban.lody_history import LodyHistoryReader
from ishiban.lody_links import is_native_linkable
from ishiban.lody_usage_api import mount_usage
from ishiban.mcp_portfolio import portfolio_tool
from ishiban.mcp_sessions import SessionBindings, session_tools
from ishiban.mcp_studio import studio_tools
from ishiban.pull_request_details import PullRequestTitles
from ishiban.roadmap_files import BankFiles
from ishiban.roadmap_prompt_api import RoadmapPrompts
from ishiban.session_conversations import SessionConversations
from ishiban.session_history import SessionHistoryReader
from ishiban.session_history_api import SessionHistoryResource
from ishiban.session_reads import ReadCapabilities
from ishiban.session_recency_api import SessionRecencyResource
from ishiban.session_show import SessionShowReader
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.storage.session_queries import session_queries
from ishiban.studio_api import mount_studio
from ishiban.task_annotations_api import AnnotationStream, TaskAnnotationsResource
from ishiban.workspace_protocol import WorkspaceApp
from ishiban.xdg_paths import resolve_config_path

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.mcp_contract import Tool
    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store

HEARTBEAT_POLLS = 60
SOURCE_EVENT_TYPES = {"collector": "source"}
type _AnnotationQueue = asyncio.Queue[dict[str, object] | None]


def parse_cursor(header: str | None, query: str | None) -> int:
    """Parse a safe cursor with Last-Event-ID taking reconnect precedence.

    Returns
    -------
    int
        Validated journal position.

    Raises
    ------
    falcon.HTTPBadRequest
        If the cursor is not a supported nonnegative integer.

    Examples
    --------
    >>> parse_cursor("12", "2")
    12
    """
    value = query if query is not None else "0"
    if header is not None:
        value = header
    try:
        return parse_event_id(value)
    except ValueError as error:
        raise falcon.HTTPBadRequest(description=str(error)) from error


class EventsResource:
    """Replay bounded committed batches before continuously polling for updates."""

    def __init__(
        self,
        store: Store,
        annotations: AnnotationStream | None = None,
        *,
        board: BoardPresentation,
    ) -> None:
        """Use the same explicit owner and capability policy as the snapshot."""
        self.store = store
        self.annotations = annotations
        self.board = board

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Resume after the browser's Last-Event-ID when it is present."""
        cursor = parse_cursor(req.get_header("Last-Event-ID"), req.get_param("after"))
        resp.set_header("X-Accel-Buffering", "no")
        resp.sse = self.tail(cursor)

    async def tail(self, cursor: int) -> cabc.AsyncGenerator[asgi.SSEvent]:
        """Yield immutable post-commit events, annotation updates, and heartbeats.

        For example, a client pausing between batches uses bounded memory and
        can resume the remaining journal after disconnecting.

        Yields
        ------
        asgi.SSEvent
            Committed replay items, annotation updates, or heartbeat comments.
        """
        current_cursor = await self.store.current_cursor()
        if cursor > current_cursor:
            yield self._reset_event("cursor_ahead")
            return
        annotation_queue = None
        baseline = None
        if self.annotations is not None:
            async with self.annotations.coordinator.commit_scope():
                annotations, revision = await self.store.annotations.read_snapshot()
                baseline = {
                    "workspaceId": self.store.workspace_id,
                    "annotations": annotations,
                    "revision": revision,
                }
                annotation_queue = self.annotations.broadcaster.register()
        try:
            if baseline is not None:
                yield asgi.SSEvent(event="annotation_baseline", json=baseline)
            async for event in self._stream_updates(cursor, annotation_queue):
                yield event
        except StorageUnavailableError:
            # The headers have already been sent. End the stream so the client
            # can retry the unacknowledged batch from its last event ID.
            return
        finally:
            if self.annotations is not None and annotation_queue is not None:
                self.annotations.broadcaster.unregister(annotation_queue)

    async def _stream_updates(
        self,
        cursor: int,
        annotation_queue: _AnnotationQueue | None,
    ) -> cabc.AsyncGenerator[asgi.SSEvent]:
        """Interleave journal replay batches with live annotation broadcasts.

        Yields
        ------
        asgi.SSEvent
            Journal replay items, annotation updates, reset notices, or heartbeats.
        """
        idle = 0
        while True:
            annotation_events, needs_reset = drain_annotations(annotation_queue)
            for payload in annotation_events:
                yield asgi.SSEvent(event="annotation", json=payload)
            if needs_reset:
                yield self._reset_event("annotation_overflow")
                return
            rows = await self._current_views(cursor)
            for row in rows:
                cursor = int(str(row["cursor"]))
                category = SOURCE_EVENT_TYPES.get(row["source"], "observation")
                yield asgi.SSEvent(json=row, event=category, event_id=str(cursor))
            idle, event, should_stop = await self._idle_step(
                idle, annotation_queue, has_activity=bool(rows or annotation_events)
            )
            if event is not None:
                yield event
            if should_stop:
                return

    async def _idle_step(
        self,
        idle: int,
        annotation_queue: _AnnotationQueue | None,
        *,
        has_activity: bool,
    ) -> tuple[int, asgi.SSEvent | None, bool]:
        """Reset idle on replay, or wait for an annotation or heartbeat.

        Returns
        -------
        tuple[int, asgi.SSEvent | None, bool]
            Updated idle poll count, optional SSE event, and stream stop flag.
        """
        if has_activity:
            return 0, None, False
        if annotation_queue is None:
            await asyncio.sleep(0.25)
            received, payload = False, None
        else:
            received, payload = await wait_for_annotation_or_poll(annotation_queue)
        if received:
            if payload is None:
                return 0, self._reset_event("annotation_overflow"), True
            return 0, asgi.SSEvent(event="annotation", json=payload), False
        next_idle = idle + 1
        if next_idle >= HEARTBEAT_POLLS:
            return 0, asgi.SSEvent(comment="heartbeat"), False
        return next_idle, None, False

    def _reset_event(self, reason: str) -> asgi.SSEvent:
        """Build one workspace-scoped reset_required SSE event.

        Returns
        -------
        asgi.SSEvent
            The formatted reset event naming the workspace and reason.
        """
        return asgi.SSEvent(
            event="reset_required",
            json={"reason": reason, "workspaceId": self.store.workspace_id},
        )

    async def _current_views(self, cursor: int) -> list[dict[str, object]]:
        """Overlay current activity on one committed replay batch.

        Returns
        -------
        list[dict[str, object]]
            Replay rows with current cached activity overlaid.

        Raises
        ------
        ReplayUnavailableError
            If the registry cannot resolve the batch before delivery.
        """
        try:
            return await replay(self.store, self.board, cursor)
        except ReplayUnavailableError as error:
            report_owner_failure(self.store.workspace_id, error.size, surface="events")
            raise


def _mount_reads(
    app: asgi.App, store: Store, readers: SessionReads, titles: PullRequestTitles
) -> list[Tool]:
    """Share each owner-routed read between its path and query aliases.

    Returns
    -------
    list
        Session operations bound to the same caches.
    """
    resolver = mount_activity(app, store, readers)
    app.add_route("/api/v1/sessions/recency", SessionRecencyResource(readers))
    agent_resource = AgentDetailsResource(readers)
    app.add_route("/api/v1/sessions/{session_id}/agent", agent_resource)
    app.add_route("/api/v1/session-agent", agent_resource)
    history = SessionHistoryReader(readers)
    conversations = SessionConversations(
        history, store.turn_evidence, events=readers.events
    )
    app.add_route(
        "/api/v1/studio/history", SessionHistoryResource(history, conversations)
    )
    resource = PullRequestDetailsResource(store, titles)
    app.add_route("/api/v1/sessions/{session_id}/pull-requests", resource)
    app.add_route("/api/v1/session-pull-requests", resource)

    return session_tools(
        SessionBindings(readers, store, resolver, history, conversations, titles)
    )


def _mount_prompts(
    app: asgi.App, cfg: AppConfig, workspace_id: str
) -> BankFiles | None:
    """Serve portable prompt files from the operator's configuration root.

    Returns
    -------
    BankFiles or None
        The shared local bank when configured.
    """
    try:
        bank = BankFiles(resolve_config_path(cfg.config_directory, environ=os.environ))
    except ValueError:
        # Prompt requests report the missing directory. The board needs none.
        bank = None
    app.add_route("/api/v1/roadmap-prompts", RoadmapPrompts(bank, workspace_id))
    return bank


def _mount_board(
    app: asgi.App, store: Store, board: BoardPresentation, cfg: AppConfig
) -> None:
    """Share one board policy and signed preference between its public views."""
    app.add_route("/api/v1/event-log", EventLogResource(store.log.reader))
    app.add_route("/health", HealthResource())
    app.add_route("/ready", HealthResource(store))
    cookies = InterfaceStateCookies(default_cookie_secret(cfg))
    session = SessionResource(store, board)
    app.add_route("/.json", DashboardDumpResource(store, board))
    app.add_route("/api/v1/snapshot", SnapshotResource(store, board, cookies))
    app.add_route("/api/v1/interface-state", InterfaceStateResource(cookies))
    app.add_route("/api/v1/sessions/{session_id}", session)
    app.add_route("/api/v1/session-detail", session)


def create_app(
    store: Store,
    assets: pathlib.Path | AppConfig | None = None,
    *,
    sources: ApiReaders | None = None,
    cookie_secret: bytes | None = None,
) -> WorkspaceApp:
    """Build the read-only ASGI application and optional same-origin static UI.

    For example, ``create_app(store, Path('dist'))`` serves a Bun-built board.

    Returns
    -------
    asgi.App
        Application with read-only API routes and optional static assets.
    """
    sources = sources or ApiReaders()
    cfg = resolve_app_config(assets, cookie_secret=cookie_secret)
    sources = dc.replace(
        sources, workspace_slug=cfg.workspace_slug or sources.workspace_slug
    )
    slug = sources.workspace_slug or store.workspace_id
    board = BoardPresentation(
        BoardQueries(store.workspace_id, store.registry, sources, is_native_linkable)
    )
    activity = LazyActivity(store.workspace_id, slug)
    show_reader = SessionShowReader(store.workspace_id, slug)
    github = AppPullRequestLookup(cfg.github_transport)
    studio = cfg.studio_service or build_default_studio_service(store, cfg)
    queries = session_queries(store)
    annotations = AnnotationStream()
    app = WorkspaceApp(
        middleware=[Lifecycle(store, (activity, show_reader, github, studio))]
    )
    _mount_board(app, store, board, cfg)
    app.add_route(
        "/api/v1/task-annotations", TaskAnnotationsResource(store, annotations)
    )
    app.bind_protocol(
        store,
        board,
        annotations,
        [
            mount_usage(app),
            portfolio_tool(studio),
            *_mount_reads(
                app,
                store,
                sources.bind(
                    queries,
                    ReadCapabilities(
                        activity=activity.read,
                        agent=agent_reader(
                            LocalAgentEvidence(queries, studio), slug, show_reader
                        ).read,
                        recency=show_reader.read,
                        history=LodyHistoryReader(store.workspace_id, slug).read,
                    ),
                ),
                PullRequestTitles(lookup=github),
            ),
            *studio_tools(
                studio, _mount_prompts(app, cfg, store.workspace_id), store.workspace_id
            ),
        ],
    )
    mount_studio(app, studio)
    app.add_route("/api/v1/events", EventsResource(store, annotations, board=board))
    if cfg.assets is not None and cfg.assets.is_dir():
        app.add_static_route("/", cfg.assets, fallback_filename="index.html")
    return app
