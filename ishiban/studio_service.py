"""Coordinate workspace-scoped Studio reads, cache refresh and fallback."""

import asyncio
import functools
import logging
import typing as typ

import sqlalchemy.exc as sa_exc

from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_resolution import RoadmapRevision, parse_revision
from ishiban.storage.remote_cache import RemoteCacheStore, is_cache_damage
from ishiban.storage.remote_cache_lody import read_cached_lody_catalogues
from ishiban.storage.remote_cache_queries import list_cached_issues, touch_issue_access
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_execplan import ExecPlans
from ishiban.studio_flights import SyncFlights, log_failed_sync
from ishiban.studio_github import (
    StudioGitHubSync,
    parse_repo_slug,
    read_cached_issue_detail,
)
from ishiban.studio_github_readers import (
    IssueQueryFilters,
    matches_issue_filters,
    read_cached_repositories,
    repository_statuses,
)
from ishiban.studio_lody import StudioLodyReader, SyncOutcome
from ishiban.studio_recovery import recovers_cache
from ishiban.studio_responses import (
    LinkedRepositories,
    StudioResponse,
    missing_issue_response,
    studio_response,
)
from ishiban.studio_roadmap import RoadmapRead, Roadmaps, or_unavailable

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban.github_app_transport import GitHubAppTransport

__all__ = [
    "IssueQueryFilters",
    "StudioResponse",
    "StudioService",
    "StudioServiceConfig",
]

LOGGER = logging.getLogger(__name__)


class StudioService:
    """Read-through coordinator for GitHub issues and Lody dispatch catalogues."""

    def __init__(self, config: StudioServiceConfig) -> None:
        """Bind workspace identity, disposable cache root, and lazy clients."""
        self._config = config
        self.cache = RemoteCacheStore(config.cache_directory, clock=config.clock)
        self._roadmaps = Roadmaps(config.workspace_id, self.cache, config.exporter)
        self._lody = config.lody_reader or StudioLodyReader()
        self._transport: GitHubAppTransport | None = None
        self._github: StudioGitHubSync | None = None
        self._initialized = False
        self._init_lock = asyncio.Lock()
        self._flights = SyncFlights(self.cache)

    async def initialize(self) -> None:
        """Ensure the disposable ``remote-cache.sqlite3`` schema is ready."""
        async with self._init_lock:
            if not self._initialized:
                await self.cache.initialize()
                if self._transport is not None:
                    await self._bind_identity(self._transport)
                self._flights.reopen()
                self._initialized = True

    async def rebuild_cache(self, damaged: AsyncEngine) -> None:
        """Replace a damaged cache once, however many reads find the damage."""
        async with self._init_lock:
            if self._initialized and self.cache.is_open_on(damaged):
                self._initialized = False
                self.cache.roadmap_access.begin_reset()
                await self._flights.close()
                await self.cache.discard()
        await self.initialize()

    async def close(self) -> None:
        """Cancel in-flight syncs and release transport and SQLite connections."""
        await self._flights.close()
        if self._transport is not None:
            await self._transport.close()
            self._transport = self._github = None
        await self.cache.close()

    async def _bind_identity(self, transport: GitHubAppTransport) -> None:
        """Bind the open cache, new or rebuilt, to the App that fills it."""
        await self.cache.ensure_github_app_id(transport.app_id, transport.api_base_url)

    async def _get_github_sync(self) -> tuple[StudioGitHubSync | None, str | None]:
        """Build and bind the shared GitHub App client once, on first use.

        Returns
        -------
        tuple[StudioGitHubSync or None, str or None]
            Active sync adapter, or ``(None, category)`` when auth config fails.
        """
        async with self._init_lock:
            if self._github is not None:
                return self._github, None
            try:
                transport = self._config.build_transport()
            except GitHubAppError as error:
                return None, error.category
            try:
                await self._bind_identity(transport)
            except BaseException:
                await transport.close()
                raise
            self._transport = transport
            self._github = StudioGitHubSync(self.cache, transport)
            return self._github, None

    async def _ensure_repositories(
        self, *, force: bool
    ) -> tuple[SyncOutcome | None, SyncOutcome | None]:
        """Refresh linked repos and installation access if due.

        Returns
        -------
        tuple[SyncOutcome or None, SyncOutcome or None]
            Lody and GitHub refresh outcomes.
        """
        ws_id, ws_slug = self._config.workspace_id, self._config.workspace_slug
        lody_out = await self._refresh_lody(
            "github_repositories",
            lambda: self._lody.sync_workspace_repositories(self.cache, ws_id, ws_slug),
            force=force,
        )
        # A repository linked since the last check would otherwise look refused.
        statuses = await repository_statuses(self.cache, ws_id)
        gh_out = await self._refresh_github(
            ("github_app_installations", ws_id),
            lambda gh: gh.sync_installations(ws_id),
            force=force or "unknown" in statuses.values(),
        )
        return lody_out, gh_out

    async def _linked(self) -> LinkedRepositories:
        """Return linked repositories without a known refusal.

        Returns
        -------
        LinkedRepositories
            Names eligible for direct reads, with the refresh outcomes.
        """
        links, access = await self._ensure_repositories(force=False)
        rows = await read_cached_repositories(
            self.cache, self._config.workspace_id, summaries=False
        )
        return LinkedRepositories.from_rows(rows, links, access)

    async def _run_logged(
        self,
        log_prefix: str,
        key: tuple[str, str],
        runner: cabc.Callable[[], cabc.Awaitable[SyncOutcome]],
    ) -> SyncOutcome:
        """Run one single-flight sync with ADR 0011 storage/error logging.

        Returns
        -------
        SyncOutcome
            Freshness and optional redacted failure category.

        Raises
        ------
        SQLAlchemyError
            When the cache file is damaged, so that the read can rebuild it.
        OSError
            For the same damage reported outside SQLAlchemy.
        """
        try:
            return await self._flights.run(
                key, runner, functools.partial(log_failed_sync, LOGGER, log_prefix)
            )
        except InterruptedError:
            # The cache closed first, so no finished sync reports this.
            LOGGER.warning("%s category=storage", log_prefix)
        except (sa_exc.SQLAlchemyError, OSError) as error:
            if is_cache_damage(error):
                raise
        return SyncOutcome(freshness="stale", error_category="storage")

    async def _refresh_lody(
        self,
        resource_kind: str,
        runner: cabc.Callable[[], cabc.Awaitable[SyncOutcome]],
        *,
        force: bool,
    ) -> SyncOutcome | None:
        """Run one Lody sync when forced or stale.

        Returns
        -------
        SyncOutcome or None
            Outcome when executed, or ``None`` on a fresh cache hit.
        """
        ws_id = self._config.workspace_id
        if reuse := await self._flights.reuse((resource_kind, ws_id), force=force):
            return reuse
        return await self._run_logged(
            "Studio Lody catalogue unavailable", (resource_kind, ws_id), runner
        )

    async def _refresh_github(
        self,
        key: tuple[str, str],
        runner: cabc.Callable[[StudioGitHubSync], cabc.Awaitable[SyncOutcome]],
        *,
        force: bool,
    ) -> SyncOutcome | None:
        """Run one GitHub App sync when forced or stale.

        Returns
        -------
        SyncOutcome or None
            Outcome when executed, or ``None`` on a fresh cache hit.
        """
        github, auth_category = await self._get_github_sync()
        if github is None:
            category = auth_category or "auth"
            LOGGER.warning("Studio GitHub sync unavailable category=%s", category)
            return SyncOutcome(freshness="stale", error_category=category)
        if reuse := await self._flights.reuse(key, force=force):
            return reuse
        return await self._run_logged(
            "Studio GitHub sync unavailable", key, lambda: runner(github)
        )

    @recovers_cache
    async def get_repositories(self, *, force_refresh: bool = False) -> StudioResponse:
        """Return workspace-linked repositories reconciled with GitHub App access.

        Returns
        -------
        StudioResponse
            Repository list with freshness metadata.
        """
        ws_id = self._config.workspace_id
        lody_out, gh_out = await self._ensure_repositories(force=force_refresh)
        repos = await read_cached_repositories(self.cache, ws_id)
        payload = {"workspaceId": ws_id, "repositories": repos}
        return studio_response(payload, (lody_out, gh_out), is_empty=not repos)

    async def get_roadmap(
        self,
        repo: str,
        *,
        refresh: bool,
        revision: RoadmapRevision = RoadmapRevision.HEAD,
    ) -> RoadmapRead:
        """Return a linked roadmap such as leynos/mapsplice after checking access.

        This read can contact GitHub, run ``mapsplice`` and update the disposable
        remote cache. ``refresh`` ignores the last result kept in memory.

        A value that is not a revision raises ``UnknownRevisionError`` before
        any read.

        Returns
        -------
        RoadmapRead
            The document or why there is none.
        """
        repository = "/".join(parse_repo_slug(repo))
        # Annotations are not enforced at run time, and the value selects a query.
        revision = parse_revision(revision)
        read = self._read_roadmap(repository, revision, refresh=refresh)
        return await or_unavailable(read)

    @recovers_cache
    async def _read_roadmap(
        self, repository: str, revision: RoadmapRevision, *, refresh: bool
    ) -> RoadmapRead:
        """Check access before any roadmap read, for example of leynos/mapsplice.

        Returns
        -------
        RoadmapRead
            The document or why there is none.
        """
        linked = await self._linked()
        if repository not in linked.names:
            return RoadmapRead("unlinked" if linked.is_known else "unavailable")
        if self._transport is None:
            return RoadmapRead("unavailable")
        recent = None if refresh else await self._roadmaps.recent(repository, revision)
        if recent is not None:
            return recent
        return await self._roadmaps.refresh(
            self._transport, repository, is_forced=refresh, revision=revision
        )

    @recovers_cache
    async def get_execplan(self, repo: str, number: str) -> StudioResponse:
        """Find a linked repository's plan for one task, for example 1.2.3.

        Returns
        -------
        StudioResponse
            A nullable plan, or an error status without access or evidence.
        """
        repository = "/".join(parse_repo_slug(repo))
        linked = await self._linked()
        if repository not in linked.names:
            return linked.unlisted({})
        if self._transport is None:
            return StudioResponse({}, "unavailable")
        plans = ExecPlans(self.cache, self._transport, repository)
        return await plans.read(self._config.workspace_id, number)

    @recovers_cache
    async def get_issues(
        self,
        *,
        repository: str | None = None,
        filters: IssueQueryFilters | None = None,
        force_refresh: bool = False,
    ) -> StudioResponse:
        """Return cached open issues, refreshing on miss or explicit request.

        Returns
        -------
        StudioResponse
            Issue summaries with freshness metadata.
        """
        repo_key = None if repository is None else "/".join(parse_repo_slug(repository))
        linked = await self._linked()
        if repo_key is not None and repo_key not in linked.names:
            return linked.unlisted({"issues": []})
        outcome = (
            None
            if repo_key is None
            else await self._refresh_github(
                ("github_issues_list", repo_key),
                lambda gh: gh.sync_repository_issues(repo_key),
                force=force_refresh,
            )
        )
        cached = await list_cached_issues(self.cache, repository=repo_key)
        listed = linked.listable(cached)
        return studio_response(
            {
                "repository": repo_key,
                "issues": [r for r in listed if matches_issue_filters(r, filters)],
            },
            (outcome, *linked.failures),
            is_empty=not listed,
        )

    @recovers_cache
    async def get_issue_detail(
        self, repository: str, issue_number: int, *, force_refresh: bool = False
    ) -> StudioResponse:
        """Return one issue with comments and extracted CodeRabbit prompt.

        Returns
        -------
        StudioResponse
            Issue detail, or an absent or unavailable result.
        """
        repo_key = "/".join(parse_repo_slug(repository))
        linked = await self._linked()
        if repo_key not in linked.names:
            return linked.unlisted({"issue": None})
        scope_key = f"{repo_key}#{issue_number}"
        cached = await read_cached_issue_detail(self.cache, repo_key, issue_number)
        has_comments = cached is not None and cached["commentsSyncedAt"] is not None
        outcome = await self._refresh_github(
            ("github_issue_comments", scope_key),
            lambda gh: gh.sync_issue_detail(repo_key, issue_number),
            force=force_refresh or not has_comments,
        )
        if outcome is not None:
            cached = await read_cached_issue_detail(self.cache, repo_key, issue_number)
        if cached is None:
            return missing_issue_response(outcome, linked.failures)
        now = self.cache.clock.now_iso()
        await touch_issue_access(self.cache, repo_key, issue_number, now)
        return studio_response(
            {"issue": cached}, (outcome, *linked.failures), is_empty=False
        )

    @recovers_cache
    async def get_lody_catalogues(
        self, *, force_refresh: bool = False
    ) -> StudioResponse:
        """Return cached Lody machines, configs, roles, projects, and MCP servers.

        Returns
        -------
        StudioResponse
            Dispatch catalogue payload with freshness metadata.
        """
        ws_id, ws_slug = self._config.workspace_id, self._config.workspace_slug
        outcome = await self._refresh_lody(
            "lody_machines",
            lambda: self._lody.sync_dispatch_catalogues(self.cache, ws_id, ws_slug),
            force=force_refresh,
        )
        catalogues = await read_cached_lody_catalogues(self.cache, ws_id)
        payload = {"workspaceId": ws_id, **catalogues}
        is_empty = not any(catalogues.values())
        return studio_response(payload, (outcome,), is_empty=is_empty)
