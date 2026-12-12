"""Route wiring and typed application configuration for the local Falcon API.

For example, ``wire_routes(app, store, cfg, resources)`` attaches all read-only
JSON, SSE, and optional static UI routes without bloating :mod:`ishiban.api`.
"""

import dataclasses as dc
import os
import secrets
import typing as typ

from ishiban.activity_api import SessionActivityResource
from ishiban.batch_activity_api import BatchSessionActivityResource
from ishiban.dashboard_dump import DashboardDumpResource
from ishiban.inspector_api import AgentDetailsResource, PullRequestDetailsResource
from ishiban.interface_state import InterfaceStateCookies, InterfaceStateResource
from ishiban.roadmap_prompt_api import RoadmapPrompts
from ishiban.session_agent import SessionAgentDetails
from ishiban.session_history import SessionHistoryResource
from ishiban.session_recency_api import SessionRecencyResource
from ishiban.studio_api import (
    StudioIssueDetailResource,
    StudioIssuesResource,
    StudioLodyCataloguesResource,
    StudioRepositoriesResource,
    StudioRoadmapResource,
)
from ishiban.studio_service import StudioService, StudioServiceConfig
from ishiban.task_annotations_api import AnnotationBroadcaster, TaskAnnotationsResource
from ishiban.xdg_paths import select_cache_directory, select_config_directory

if typ.TYPE_CHECKING:
    import pathlib

    from falcon import asgi

    from ishiban.lazy_activity import LazyActivity
    from ishiban.pull_request_details import PullRequestTitles
    from ishiban.session_show import SessionShowReader
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class AppConfig:
    """Optional assets, workspace identity, cookies, and XDG directories."""

    assets: pathlib.Path | None = None
    workspace_slug: str | None = None
    cookie_secret: bytes | None = None
    config_directory: pathlib.Path | None = None
    cache_directory: pathlib.Path | None = None
    studio_service: StudioService | None = None


@dc.dataclass(frozen=True, slots=True)
class AppBundle:
    """Core resources, readers, cookies, and broadcaster wired onto Falcon."""

    readers: tuple[LazyActivity, SessionShowReader, PullRequestTitles]
    studio: StudioService
    snapshot: object
    session: object
    events: object
    health: object
    ready: object
    cookies: InterfaceStateCookies
    broadcaster: AnnotationBroadcaster


def build_default_studio_service(store: Store, cfg: AppConfig) -> StudioService:
    """Create the default read-only :class:`StudioService` for ``create_app``.

    Returns
    -------
    StudioService
        Configured Studio service backed by the selected cache directory.
    """
    cache_dir = cfg.cache_directory or select_cache_directory(
        None, environ=os.environ, command_chain=("serve",)
    )
    return StudioService(
        StudioServiceConfig(
            workspace_id=store.workspace_id,
            workspace_slug=cfg.workspace_slug or store.workspace_id,
            cache_directory=cache_dir,
            config_directory=cfg.config_directory,
        )
    )


def wire_routes(
    app: asgi.App,
    store: Store,
    cfg: AppConfig,
    bundle: AppBundle,
) -> None:
    """Attach every read-only API route and optional static bundle to ``app``."""
    activity, show_reader, title_reader = bundle.readers
    slug = cfg.workspace_slug or store.workspace_id
    agent_reader = SessionAgentDetails(
        store.workspace_id, slug, show_reader=show_reader
    )
    activity_resource = SessionActivityResource(store, activity)
    agent_resource = AgentDetailsResource(store, agent_reader)
    pr_resource = PullRequestDetailsResource(store, title_reader)
    config_root = select_config_directory(
        cfg.config_directory, environ=os.environ, command_chain=("serve",)
    )
    routes: tuple[tuple[str, object], ...] = (
        ("/.json", DashboardDumpResource(store, cfg.workspace_slug)),
        ("/api/v1/snapshot", bundle.snapshot),
        (
            "/api/v1/task-annotations",
            TaskAnnotationsResource(store, bundle.broadcaster),
        ),
        ("/api/v1/sessions/{session_id}", bundle.session),
        ("/api/v1/session-detail", bundle.session),
        ("/api/v1/sessions/{session_id}/activity", activity_resource),
        ("/api/v1/session-activity", activity_resource),
        ("/api/v1/sessions/activity", BatchSessionActivityResource(store, activity)),
        ("/api/v1/sessions/recency", SessionRecencyResource(store, show_reader)),
        ("/api/v1/sessions/{session_id}/agent", agent_resource),
        ("/api/v1/session-agent", agent_resource),
        ("/api/v1/sessions/{session_id}/pull-requests", pr_resource),
        ("/api/v1/session-pull-requests", pr_resource),
        ("/api/v1/interface-state", InterfaceStateResource(bundle.cookies)),
        ("/api/v1/roadmap-prompts", RoadmapPrompts(config_root, store.workspace_id)),
        ("/api/v1/studio/repositories", StudioRepositoriesResource(bundle.studio)),
        ("/api/v1/studio/history", SessionHistoryResource(store, slug)),
        ("/api/v1/studio/roadmap", StudioRoadmapResource(bundle.studio)),
        ("/api/v1/studio/issues", StudioIssuesResource(bundle.studio)),
        ("/api/v1/studio/issue", StudioIssueDetailResource(bundle.studio)),
        (
            "/api/v1/studio/lody-catalogues",
            StudioLodyCataloguesResource(bundle.studio),
        ),
        ("/api/v1/events", bundle.events),
        ("/health", bundle.health),
        ("/ready", bundle.ready),
    )
    for path, resource in routes:
        app.add_route(path, resource)
    if cfg.assets is not None and cfg.assets.is_dir():
        app.add_static_route("/", cfg.assets, fallback_filename="index.html")


def default_cookie_secret(cfg: AppConfig) -> bytes:
    """Return the configured cookie secret or generate a fresh 32-byte key.

    Returns
    -------
    bytes
        Symmetric signing secret for :class:`InterfaceStateCookies`.
    """
    return cfg.cookie_secret or secrets.token_bytes(32)
