"""Coordinated read-through service for Ishiban Studio API endpoints.

Owns lazy ``remote-cache.sqlite3`` initialization, single-flight sync
coalescing, stale-while-error fallback, and ADR 0011 redacted diagnostics
without mutating ``observatory.sqlite3`` or spawning write operations.
"""

import asyncio
import contextlib
import dataclasses as dc
import logging
import os
import typing as typ

import sqlalchemy.exc as sa_exc

from ishiban.github_app_config import GitHubAppError
from ishiban.github_transport import build_github_app_transport
from ishiban.storage.remote_cache import RemoteCacheStore, utc_now_iso
from ishiban.storage.remote_cache_lody import read_cached_lody_catalogues
from ishiban.storage.remote_cache_queries import list_cached_issues, touch_issue_access
from ishiban.studio_github import (
    StudioGitHubSync,
    parse_repo_slug,
    read_cached_issue_detail,
    read_cached_repositories,
)
from ishiban.studio_github_readers import IssueQueryFilters, matches_issue_filters
from ishiban.studio_lody import StudioLodyReader, SyncOutcome
from ishiban.studio_responses import StudioResponse, pick_freshness, studio_response
from ishiban.xdg_paths import select_config_directory

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport

__all__ = [
    "IssueQueryFilters",
    "StudioResponse",
    "StudioService",
    "StudioServiceConfig",
]

LOGGER = logging.getLogger(__name__)
_FRESH_STATUSES = frozenset({"ok", "not_modified"})


@dc.dataclass(frozen=True, slots=True)
class StudioServiceConfig:
    """Configuration dependencies for one :class:`StudioService` instance."""

    workspace_id: str
    workspace_slug: str
    cache_directory: pathlib.Path
    config_directory: pathlib.Path | None = None
    transport_factory: cabc.Callable[[], GitHubAppTransport] | None = None
    lody_reader: StudioLodyReader | None = None


class StudioService:
    """Read-through coordinator for GitHub issues and Lody dispatch catalogues."""

    def __init__(self, config: StudioServiceConfig) -> None:
        """Bind workspace identity, disposable cache root, and lazy clients."""
        self._config = config
        self.cache = RemoteCacheStore(config.cache_directory)
        self._lody = config.lody_reader or StudioLodyReader()
        self._transport: GitHubAppTransport | None = None
        self._github: StudioGitHubSync | None = None
        self._initialized = False
        self._init_lock = asyncio.Lock()
        self._in_flight: dict[tuple[str, str], asyncio.Task[SyncOutcome]] = {}

    async def initialize(self) -> None:
        """Ensure the disposable ``remote-cache.sqlite3`` schema is ready."""
        if not self._initialized:
            async with self._init_lock:
                if not self._initialized:
                    await self.cache.initialize()
                    self._initialized = True

    async def close(self) -> None:
        """Cancel in-flight syncs and release transport and SQLite connections."""
        tasks = list(self._in_flight.values())
        self._in_flight.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self._transport is not None:
            await self._transport.close()
            self._transport = self._github = None
        await self.cache.close()

    async def _get_github_sync(self) -> tuple[StudioGitHubSync | None, str | None]:
        """Serialize the first App binding before concurrent cache lookups.

        Returns
        -------
        tuple
            Shared sync adapter or a redacted configuration error.
        """
        async with self._init_lock:
            return await self._bind_github()

    async def _bind_github(self) -> tuple[StudioGitHubSync | None, str | None]:
        """Lazily construct the shared GitHub App transport for Studio reads.

        Returns
        -------
        tuple[StudioGitHubSync or None, str or None]
            Active sync adapter, or ``(None, category)`` when auth config fails.
        """
        if self._github is not None:
            return self._github, None
        try:
            transport = (
                self._config.transport_factory()
                if self._config.transport_factory is not None
                else build_github_app_transport(
                    self._config.config_directory
                    or select_config_directory(
                        None, environ=os.environ, command_chain=("serve",)
                    ),
                    environ=os.environ,
                )
            )
        except GitHubAppError as error:
            return None, error.category
        try:
            await self.cache.ensure_github_app_id(transport.app_id)
        except BaseException:
            await transport.close()
            raise
        self._transport = transport
        self._github = StudioGitHubSync(self.cache, transport)
        return self._github, None

    async def _reuse(self, key: tuple[str, str], *, force: bool) -> SyncOutcome | None:
        """Respect provider backoff even during an explicit refresh.

        Returns
        -------
        SyncOutcome or None
            Cached or stale result, or None when a read is due.
        """
        wm = await self.cache.read_watermark(*key)
        if wm is None:
            return None
        now = utc_now_iso()
        if wm.retry_after_at and now < wm.retry_after_at:
            return SyncOutcome(
                freshness="stale",
                error_category=wm.last_error_category,
                synced_at=wm.fetched_at,
            )
        if force or wm.last_status not in _FRESH_STATUSES:
            return None
        if now < wm.expires_at:
            return SyncOutcome(freshness="cached", synced_at=wm.fetched_at)
        return None

    async def _linked(self) -> set[str]:
        """Scope direct reads to the current workspace, even on a warm cache.

        Returns
        -------
        set[str]
            Linked repositories without a known access refusal.
        """
        await self.initialize()
        await self._get_github_sync()
        rows = await read_cached_repositories(self.cache, self._config.workspace_id)
        return {
            str(row["repository"])
            for row in rows
            if row["accessStatus"] in {"accessible", "unknown"}
        }

    async def _run_flight(
        self,
        key: tuple[str, str],
        runner: cabc.Callable[[], cabc.Awaitable[SyncOutcome]],
    ) -> SyncOutcome:
        """Execute one flight task and remove its key on completion.

        Returns
        -------
        SyncOutcome
            Completed sync outcome.
        """
        try:
            result = await runner()
            wm = await self.cache.read_watermark(*key)
            return dc.replace(result, synced_at=wm.fetched_at if wm else None)
        finally:
            self._in_flight.pop(key, None)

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
        """
        try:
            task = self._in_flight.get(key)
            if task is None:
                task = asyncio.create_task(self._run_flight(key, runner))
                self._in_flight[key] = task
            outcome = await asyncio.shield(task)
        except sa_exc.SQLAlchemyError, OSError:
            LOGGER.warning("%s category=storage", log_prefix)
            return SyncOutcome(freshness="stale", error_category="storage")
        if outcome.error_category is not None:
            LOGGER.warning("%s category=%s", log_prefix, outcome.error_category)
        return outcome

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
        if reuse := await self._reuse((resource_kind, ws_id), force=force):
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
        if reuse := await self._reuse(key, force=force):
            return reuse
        return await self._run_logged(
            "Studio GitHub sync unavailable", key, lambda: runner(github)
        )

    async def get_repositories(self, *, force_refresh: bool = False) -> StudioResponse:
        """Return workspace-linked repositories reconciled with GitHub App access.

        Returns
        -------
        StudioResponse
            Repository list with freshness metadata and HTTP status code.
        """
        await self.initialize()
        ws_id, ws_slug = self._config.workspace_id, self._config.workspace_slug
        lody_out = await self._refresh_lody(
            "github_repositories",
            lambda: self._lody.sync_workspace_repositories(self.cache, ws_id, ws_slug),
            force=force_refresh,
        )
        gh_out = await self._refresh_github(
            ("github_app_installations", ws_id),
            lambda gh: gh.sync_installations(ws_id),
            force=force_refresh,
        )
        repos = await read_cached_repositories(self.cache, ws_id)
        return studio_response(
            {"workspaceId": ws_id, "repositories": repos},
            (lody_out, gh_out),
            is_empty=not repos,
        )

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
            Issue summaries with freshness metadata and HTTP status code.
        """
        repo_key = (
            "/".join(parse_repo_slug(repository)) if repository is not None else None
        )
        linked = await self._linked()
        if repo_key is not None and repo_key not in linked:
            return StudioResponse({"issues": []}, status_code=404)
        outcome = (
            None
            if repo_key is None
            else await self._refresh_github(
                ("github_issues_list", repo_key),
                lambda gh: gh.sync_repository_issues(repo_key),
                force=force_refresh,
            )
        )
        all_cached = await list_cached_issues(self.cache, repository=repo_key)
        return studio_response(
            {
                "repository": repo_key,
                "issues": [
                    r
                    for r in all_cached
                    if r["repository"] in linked and matches_issue_filters(r, filters)
                ],
            },
            (outcome,),
            is_empty=not all_cached,
        )

    async def get_issue_detail(
        self, repository: str, issue_number: int, *, force_refresh: bool = False
    ) -> StudioResponse:
        """Return one issue with comments and extracted CodeRabbit prompt.

        Returns
        -------
        StudioResponse
            Issue detail payload with HTTP 200, 404, or 503 status.
        """
        repo_key = "/".join(parse_repo_slug(repository))
        if repo_key not in await self._linked():
            return StudioResponse({"issue": None}, status_code=404)
        scope_key = f"{repo_key}#{issue_number}"
        cached = await read_cached_issue_detail(self.cache, repo_key, issue_number)
        must_sync = (
            force_refresh or cached is None or cached["commentsSyncedAt"] is None
        )
        outcome = await self._refresh_github(
            ("github_issue_comments", scope_key),
            lambda gh: gh.sync_issue_detail(repo_key, issue_number),
            force=must_sync,
        )
        if outcome is not None:
            cached = await read_cached_issue_detail(self.cache, repo_key, issue_number)
        if cached is None:
            freshness, category = pick_freshness((outcome,))
            return StudioResponse(
                {"freshness": freshness, "errorCategory": category, "issue": None},
                status_code=503 if category is not None else 404,
            )
        await touch_issue_access(self.cache, repo_key, issue_number, utc_now_iso())
        return studio_response({"issue": cached}, (outcome,), is_empty=False)

    async def get_lody_catalogues(
        self, *, force_refresh: bool = False
    ) -> StudioResponse:
        """Return cached Lody machines, configs, roles, projects, and MCP servers.

        Returns
        -------
        StudioResponse
            Dispatch catalogue payload with freshness metadata and HTTP status.
        """
        await self.initialize()
        ws_id, ws_slug = self._config.workspace_id, self._config.workspace_slug
        outcome = await self._refresh_lody(
            "lody_machines",
            lambda: self._lody.sync_dispatch_catalogues(self.cache, ws_id, ws_slug),
            force=force_refresh,
        )
        catalogues = await read_cached_lody_catalogues(self.cache, ws_id)
        is_empty = not any(bool(rows) for rows in catalogues.values())
        return studio_response(
            {"workspaceId": ws_id, **catalogues}, (outcome,), is_empty=is_empty
        )
