"""Bounded read-only Lody workspace catalogue readers for Ishiban Studio.

Reuses :func:`ishiban.lody.read_json_object` with ``allow_transport_logs=True``
so ``[<workspaceId>] Remote Streams transport attached/detached`` chatter lines
are skipped cleanly under a dedicated 30 s / 4 MiB / max-2 concurrency budget.
"""

import asyncio
import typing as typ

import msgspec

from ishiban.lody import ReadLimits, read_json_object
from ishiban.protocol import ProtocolError
from ishiban.storage.remote_cache_lody import (
    replace_lody_catalogues,
    replace_workspace_repositories,
)
from ishiban.studio_lody_decoders import (
    CachedMachineRow,
    CachedWorkspaceRepoLink,
    LodyCatalogueBatch,
    decode_agent_configs,
    decode_agent_roles,
    decode_github_repositories,
    decode_machines,
    decode_mcp_servers,
    decode_projects,
)
from ishiban.studio_lody_sync import (
    LodySyncTarget,
    SyncOutcome,
    record_sync_failure,
    refreshed_lody_outcome,
    stale_lody_outcome,
)

if typ.TYPE_CHECKING:
    from ishiban.storage.remote_cache import RemoteCacheStore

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
    "record_sync_failure",
]

LODY_CATALOGUE_MAX_BYTES = 4 * 1024 * 1024
LODY_CATALOGUE_DEADLINE_SECONDS = 30.0
LODY_CATALOGUE_MAX_CONCURRENCY = 2
LODY_CATALOGUE_TTL_SECONDS = 600
LODY_REPOS_TTL_SECONDS = 1_800
_LISTED_FAILURES = (OSError, TimeoutError, ProtocolError, msgspec.DecodeError)
_REPOSITORIES = LodySyncTarget("github_repositories", LODY_REPOS_TTL_SECONDS)
_DISPATCH = LodySyncTarget("lody_machines", LODY_CATALOGUE_TTL_SECONDS)


class _CatalogueDecoder[T](typ.Protocol):
    """Decode one validated workspace-bound Lody catalogue envelope."""

    def __call__(self, data: bytes, *, expected_workspace_id: str) -> tuple[T, ...]:
        """Return rows only for the requested workspace."""
        ...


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
                args,
                executable=self._executable,
                limits=ReadLimits(
                    LODY_CATALOGUE_MAX_BYTES,
                    LODY_CATALOGUE_DEADLINE_SECONDS,
                    allow_transport_logs=True,
                ),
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

    async def _read_catalogue[T](
        self,
        resource: str,
        workspace_id: str,
        workspace_selector: str,
        decode: _CatalogueDecoder[T],
    ) -> tuple[T, ...]:
        """Read and decode one bounded catalogue for the expected workspace.

        Returns
        -------
        tuple[T, ...]
            Validated rows for this workspace only.
        """
        raw = await self._list_all(resource, workspace_selector)
        return decode(raw, expected_workspace_id=workspace_id)

    async def list_machines(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedMachineRow, ...]:
        """Read validated workspace machines, including online status and quota.

        Returns
        -------
        tuple[CachedMachineRow, ...]
            Machine rows belonging to this workspace.
        """
        return await self._read_catalogue(
            "machine", workspace_id, workspace_selector, decode_machines
        )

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
        now = store.clock.now_iso()
        try:
            repos = await self.list_repositories(workspace_id, workspace_selector)
            await replace_workspace_repositories(store, workspace_id, repos, now)
        except _LISTED_FAILURES as error:
            return await stale_lody_outcome(store, workspace_id, _REPOSITORIES, error)
        return await refreshed_lody_outcome(store, workspace_id, _REPOSITORIES, now)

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
        now = store.clock.now_iso()
        try:
            batch = await self._read_dispatch_batch(workspace_id, workspace_selector)
            await replace_lody_catalogues(store, workspace_id, batch, now)
        except ProtocolError as error:
            return await stale_lody_outcome(store, workspace_id, _DISPATCH, error)
        except ExceptionGroup as errors:
            listed, defects = errors.split(_LISTED_FAILURES)
            # One listed failure must not hide a defect in another read.
            if listed is None or defects is not None:
                raise
            return await stale_lody_outcome(
                store, workspace_id, _DISPATCH, listed.exceptions[0]
            )
        return await refreshed_lody_outcome(store, workspace_id, _DISPATCH, now)

    async def _read_dispatch_batch(
        self, workspace_id: str, workspace_selector: str
    ) -> LodyCatalogueBatch:
        """Read five catalogue sources concurrently before any cache replacement.

        Returns
        -------
        LodyCatalogueBatch
            One validated complete batch for an atomic cache write.
        """
        async with asyncio.TaskGroup() as group:
            machines = group.create_task(
                self.list_machines(workspace_id, workspace_selector)
            )
            configs = group.create_task(
                self._read_catalogue(
                    "agent-config",
                    workspace_id,
                    workspace_selector,
                    decode_agent_configs,
                )
            )
            roles = group.create_task(
                self._read_catalogue(
                    "agent-role",
                    workspace_id,
                    workspace_selector,
                    decode_agent_roles,
                )
            )
            projects = group.create_task(
                self._read_catalogue(
                    "project",
                    workspace_id,
                    workspace_selector,
                    decode_projects,
                )
            )
            servers = group.create_task(
                self._read_catalogue(
                    "mcp",
                    workspace_id,
                    workspace_selector,
                    decode_mcp_servers,
                )
            )
        return LodyCatalogueBatch(
            machines=machines.result(),
            agent_configs=configs.result(),
            agent_roles=roles.result(),
            projects=projects.result(),
            mcp_servers=servers.result(),
        )
