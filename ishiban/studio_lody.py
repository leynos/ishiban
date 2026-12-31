"""Bounded read-only Lody workspace catalogue readers for Ishiban Studio.

Reuses :func:`ishiban.lody.read_json_object` with ``allow_transport_logs=True``
so ``[<workspaceId>] Remote Streams transport attached/detached`` chatter lines
are skipped cleanly under a dedicated 30 s / 4 MiB / max-2 concurrency budget.
"""

import asyncio
import typing as typ

from ishiban.lody import ReadLimits, read_json_object
from ishiban.lody_admission import DeferredError
from ishiban.storage.remote_cache_lody import (
    replace_lody_catalogues,
    replace_workspace_repositories,
    require_storable_rows,
)
from ishiban.studio_catalogue_refresh import (
    CATALOGUE_TTL_SECONDS,
    LISTED_FAILURES,
    CatalogueRefresh,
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
    DEFERRED,
    LodySyncTarget,
    SyncOutcome,
    record_sync_failure,
    refreshed_lody_outcome,
    stale_lody_outcome,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage.remote_cache import RemoteCacheStore

__all__ = [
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
LODY_REPOS_TTL_SECONDS = 1_800
_REPOSITORIES = LodySyncTarget("github_repositories", LODY_REPOS_TTL_SECONDS)
_DISPATCH = LodySyncTarget("lody_machines", CATALOGUE_TTL_SECONDS)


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

    def __init__(
        self, *, executable: str = "lody", refresh: CatalogueRefresh | None = None
    ) -> None:
        """Create one bounded Lody catalogue reader."""
        self.refresh: CatalogueRefresh = refresh or CatalogueRefresh()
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
        except LISTED_FAILURES as error:
            return await stale_lody_outcome(store, workspace_id, _REPOSITORIES, error)
        return await refreshed_lody_outcome(
            store,
            workspace_id,
            _REPOSITORIES,
            (now, store.clock.after_iso(LODY_REPOS_TTL_SECONDS)),
        )

    async def sync_dispatch_catalogues(
        self,
        store: RemoteCacheStore,
        workspace_id: str,
        workspace_selector: str,
    ) -> SyncOutcome:
        """Refresh all five Lody dispatch catalogues atomically in the cache.

        The snapshot carries the time of its oldest part. A refresh that runs
        out of permitted starts keeps its parts for the next call.

        Returns
        -------
        SyncOutcome
            ``refreshed``, or ``stale`` with a redacted category. ``deferred``
            records no provider failure, because no command ran.
        """
        sources = self._dispatch_sources(workspace_id, workspace_selector)
        try:
            parts = await self.refresh.collect(workspace_id, store.clock, sources)
        except DeferredError as error:
            if error.retry_after is not None:
                return SyncOutcome(freshness="stale", error_category=DEFERRED)
            return await stale_lody_outcome(store, workspace_id, _DISPATCH, error)
        except LISTED_FAILURES as error:
            return await stale_lody_outcome(store, workspace_id, _DISPATCH, error)
        batch = LodyCatalogueBatch(
            **typ.cast(
                "dict[str, typ.Any]", {name: part.rows for name, part in parts.items()}
            )
        )
        oldest = min(parts.values(), key=lambda part: part.fetched_at)
        await replace_lody_catalogues(store, workspace_id, batch, oldest.fetched_at)
        outcome = await refreshed_lody_outcome(
            store, workspace_id, _DISPATCH, (oldest.fetched_at, oldest.expires_at)
        )
        self.refresh.finish()
        return outcome

    def _dispatch_sources(
        self, workspace_id: str, workspace_selector: str
    ) -> dict[str, cabc.Callable[[], cabc.Awaitable[tuple[object, ...]]]]:
        """Bind each snapshot field to the one command that supplies it.

        Returns
        -------
        dict
            Readers keyed by :class:`LodyCatalogueBatch` field.
        """

        def bind[T](
            resource: str, decode: _CatalogueDecoder[T]
        ) -> cabc.Callable[[], cabc.Awaitable[tuple[object, ...]]]:
            """Delay one catalogue read until a start is offered.

            Returns
            -------
            collections.abc.Callable
                A read of one resource, checked against the cache's row limit.
            """

            async def read() -> tuple[object, ...]:
                """Refuse here a part that the cache could never store.

                Returns
                -------
                tuple[object, ...]
                    Validated rows for this workspace.
                """
                rows = await self._read_catalogue(
                    resource, workspace_id, workspace_selector, decode
                )
                require_storable_rows(rows)
                return rows

            return read

        return {
            "machines": bind("machine", decode_machines),
            "agent_configs": bind("agent-config", decode_agent_configs),
            "agent_roles": bind("agent-role", decode_agent_roles),
            "projects": bind("project", decode_projects),
            "mcp_servers": bind("mcp", decode_mcp_servers),
        }
