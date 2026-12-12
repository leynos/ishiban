"""Bounded read-only Lody workspace catalogue readers for Ishiban Studio.

Reuses :func:`ishiban.lody.read_json_object` with ``allow_transport_logs=True``
so ``[<workspaceId>] Remote Streams transport attached/detached`` chatter lines
are skipped cleanly under a dedicated 30 s / 4 MiB / max-2 concurrency budget.
"""

import asyncio
import dataclasses as dc
import datetime as dt
import typing as typ

import msgspec

from ishiban.lody import read_json_object
from ishiban.protocol import ProtocolError
from ishiban.storage.remote_cache import RemoteCacheStore, SyncWatermark, utc_now_iso
from ishiban.storage.remote_cache_lody import (
    replace_lody_catalogues,
    replace_workspace_repositories,
)
from ishiban.studio_lody_decoders import (
    CachedAgentConfigRow,
    CachedAgentRoleRow,
    CachedMachineRow,
    CachedMcpServerRow,
    CachedProjectRow,
    CachedWorkspaceRepoLink,
    LodyCatalogueBatch,
    decode_agent_configs,
    decode_agent_roles,
    decode_github_repositories,
    decode_machines,
    decode_mcp_servers,
    decode_projects,
)

__all__ = [
    "LODY_CATALOGUE_TTL_SECONDS",
    "LODY_REPOS_TTL_SECONDS",
    "StudioLodyReader",
    "SyncOutcome",
    "decode_agent_configs",
    "decode_agent_roles",
    "decode_github_repositories",
    "decode_machines",
    "decode_mcp_servers",
    "decode_projects",
    "future_utc_iso",
    "record_sync_failure",
]

LODY_CATALOGUE_MAX_BYTES = 4 * 1024 * 1024
LODY_CATALOGUE_DEADLINE_SECONDS = 30.0
LODY_CATALOGUE_MAX_CONCURRENCY = 2
LODY_CATALOGUE_TTL_SECONDS = 600
LODY_REPOS_TTL_SECONDS = 1_800
MAX_BACKOFF_SECONDS = 900


@dc.dataclass(frozen=True, slots=True)
class SyncOutcome:
    """Result metadata produced by one bounded Studio sync operation."""

    freshness: typ.Literal["cached", "refreshed", "stale", "revalidated"]
    error_category: str | None = None
    synced_at: str | None = None


def future_utc_iso(seconds: int) -> str:
    """Return an ISO-8601 UTC timestamp ``seconds`` from now.

    Returns
    -------
    str
        UTC timestamp string with trailing ``Z``.
    """
    target = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds)
    return target.isoformat().replace("+00:00", "Z")


def _lody_error_category(error: BaseException) -> str:
    """Map one Lody CLI failure to its fixed ADR 0011 diagnostic category.

    Returns
    -------
    str
        One of ``deadline``, ``protocol``, or ``cli``.
    """
    match error:
        case TimeoutError():
            return "deadline"
        case ProtocolError() | msgspec.DecodeError():
            return "protocol"
        case _:
            return "cli"


async def record_sync_failure(
    store: RemoteCacheStore,
    resource_kind: str,
    scope_key: str,
    failure: tuple[str, int | None],
) -> None:
    """Persist exponential backoff metadata after one failed upstream sync."""
    category, retry_after_seconds = failure
    previous = await store.read_watermark(resource_kind, scope_key)
    failures = 1 if previous is None else previous.consecutive_failures + 1
    delay = (
        retry_after_seconds
        if retry_after_seconds is not None and retry_after_seconds > 0
        else min(MAX_BACKOFF_SECONDS, 30 * (2 ** min(10, failures - 1)))
    )
    now = utc_now_iso()
    await store.write_watermark(
        SyncWatermark(
            resource_kind=resource_kind,
            scope_key=scope_key,
            fetched_at=previous.fetched_at if previous else now,
            expires_at=now,
            last_status="error",
            etag=None if previous is None else previous.etag,
            last_error_category=category,
            consecutive_failures=failures,
            retry_after_at=future_utc_iso(delay),
        )
    )


class StudioLodyReader:
    """Bounded read-only Lody CLI adapter for Studio workspace catalogues.

    Limits concurrent child processes to two, skips Remote Streams transport
    prelude/epilogue chatter, and enforces 30 s / 4 MiB bounds.
    """

    def __init__(self, *, executable: str = "lody") -> None:
        """Create one bounded Lody catalogue reader."""
        self._executable = executable
        self._semaphore = asyncio.Semaphore(LODY_CATALOGUE_MAX_CONCURRENCY)

    async def _run_json(self, args: tuple[str, ...]) -> bytes:
        """Execute one bounded Lody list command under the concurrency cap.

        Returns
        -------
        bytes
            Validated raw JSON object payload.
        """
        async with self._semaphore:
            return await read_json_object(
                (self._executable, *args),
                max_bytes=LODY_CATALOGUE_MAX_BYTES,
                deadline_seconds=LODY_CATALOGUE_DEADLINE_SECONDS,
                allow_transport_logs=True,
            )

    async def _list_all(self, resource: str, selector: str) -> bytes:
        """Request every page, including local projects for the project catalogue.

        Returns
        -------
        bytes
            Bounded workspace envelope.
        """
        flags = ("--catalog",) if resource == "project" else ()
        return await self._run_json((
            resource,
            "list",
            "--workspace",
            selector,
            *flags,
            "--all-pages",
            "--json",
        ))

    async def list_repositories(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedWorkspaceRepoLink, ...]:
        """Read linked GitHub repositories for one workspace.

        Returns
        -------
        tuple[CachedWorkspaceRepoLink, ...]
            Normalized linked repository descriptors.
        """
        raw = await self._run_json((
            "github",
            "list",
            "--workspace",
            workspace_selector,
            "--json",
        ))
        return decode_github_repositories(raw, expected_workspace_id=workspace_id)

    async def list_machines(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedMachineRow, ...]:
        """Read workspace machines including online status and quota.

        Returns
        -------
        tuple[CachedMachineRow, ...]
            Validated machine descriptors.
        """
        raw = await self._list_all("machine", workspace_selector)
        return decode_machines(raw, expected_workspace_id=workspace_id)

    async def list_agent_configs(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedAgentConfigRow, ...]:
        """Read workspace agent configurations.

        Returns
        -------
        tuple[CachedAgentConfigRow, ...]
            Validated agent-config rows.
        """
        raw = await self._list_all("agent-config", workspace_selector)
        return decode_agent_configs(raw, expected_workspace_id=workspace_id)

    async def list_agent_roles(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedAgentRoleRow, ...]:
        """Read workspace agent roles.

        Returns
        -------
        tuple[CachedAgentRoleRow, ...]
            Validated agent-role rows.
        """
        raw = await self._list_all("agent-role", workspace_selector)
        return decode_agent_roles(raw, expected_workspace_id=workspace_id)

    async def list_projects(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedProjectRow, ...]:
        """Read workspace local and GitHub project entries.

        Returns
        -------
        tuple[CachedProjectRow, ...]
            Validated project catalogue rows.
        """
        raw = await self._list_all("project", workspace_selector)
        return decode_projects(raw, expected_workspace_id=workspace_id)

    async def list_mcp_servers(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedMcpServerRow, ...]:
        """Read workspace MCP server definitions.

        Returns
        -------
        tuple[CachedMcpServerRow, ...]
            Validated MCP server rows.
        """
        raw = await self._list_all("mcp", workspace_selector)
        return decode_mcp_servers(raw, expected_workspace_id=workspace_id)

    async def sync_workspace_repositories(
        self,
        store: RemoteCacheStore,
        workspace_id: str,
        workspace_selector: str,
    ) -> SyncOutcome:
        """Refresh linked workspace repositories in ``remote-cache.sqlite3``.

        Returns
        -------
        SyncOutcome
            ``refreshed`` on success or ``stale`` with redacted category on error.
        """
        now = utc_now_iso()
        try:
            repos = await self.list_repositories(workspace_id, workspace_selector)
        except (OSError, TimeoutError, ProtocolError, msgspec.DecodeError) as error:
            category = _lody_error_category(error)
            await record_sync_failure(
                store, "github_repositories", workspace_id, (category, None)
            )
            return SyncOutcome(freshness="stale", error_category=category)
        await replace_workspace_repositories(store, workspace_id, repos, now)
        await store.write_watermark(
            SyncWatermark(
                resource_kind="github_repositories",
                scope_key=workspace_id,
                fetched_at=now,
                expires_at=future_utc_iso(LODY_REPOS_TTL_SECONDS),
                last_status="ok",
            )
        )
        return SyncOutcome(freshness="refreshed")

    async def sync_dispatch_catalogues(
        self,
        store: RemoteCacheStore,
        workspace_id: str,
        workspace_selector: str,
    ) -> SyncOutcome:
        """Refresh all five Lody dispatch catalogues atomically in the cache.

        Returns
        -------
        SyncOutcome
            ``refreshed`` on success or ``stale`` with redacted category on error.
        """
        now = utc_now_iso()
        try:
            async with asyncio.TaskGroup() as group:
                machines = group.create_task(
                    self.list_machines(workspace_id, workspace_selector)
                )
                configs = group.create_task(
                    self.list_agent_configs(workspace_id, workspace_selector)
                )
                roles = group.create_task(
                    self.list_agent_roles(workspace_id, workspace_selector)
                )
                projects = group.create_task(
                    self.list_projects(workspace_id, workspace_selector)
                )
                servers = group.create_task(
                    self.list_mcp_servers(workspace_id, workspace_selector)
                )
        except ExceptionGroup as errors:
            error = errors.exceptions[0]
            if not isinstance(
                error, (OSError, TimeoutError, ProtocolError, msgspec.DecodeError)
            ):
                raise
            category = _lody_error_category(error)
            await record_sync_failure(
                store, "lody_machines", workspace_id, (category, None)
            )
            return SyncOutcome(freshness="stale", error_category=category)
        batch = LodyCatalogueBatch(
            machines=machines.result(),
            agent_configs=configs.result(),
            agent_roles=roles.result(),
            projects=projects.result(),
            mcp_servers=servers.result(),
        )
        await replace_lody_catalogues(store, workspace_id, batch, now)
        await store.write_watermark(
            SyncWatermark(
                resource_kind="lody_machines",
                scope_key=workspace_id,
                fetched_at=now,
                expires_at=future_utc_iso(LODY_CATALOGUE_TTL_SECONDS),
                last_status="ok",
            )
        )
        return SyncOutcome(freshness="refreshed")
