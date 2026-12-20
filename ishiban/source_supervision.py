"""Compose bounded, independently reconnecting sources under one workspace lock.

The primary collector and its peers share MAX_SOURCES slots in total.
CollectorOptions supplies the adapter factories. Each SourceScope directs
Collector.run_source to its own generation, readiness and checkpoint reader.
ObservationJournal fences peer writes while refresh permits limit the group.
"""

import asyncio
import dataclasses as dc
import typing as typ

from ishiban.observation_journal import SourceIdentityError, SupersededGenerationError
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.source_policy import owns_collector
from ishiban.source_refresh import RefreshDiagnostics, RefreshPolicy

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import collector
    from ishiban.collector_wiring import CollectorOptions
    from ishiban.observation import CataloguePage, SourcePorts
    from ishiban.observation_journal import ObservationJournal, SourceLifecycle

MAX_SOURCES = 4
MAX_REFRESHES = 2
type Checkpoint = cabc.Callable[[str], cabc.Awaitable[int | None]]


@dc.dataclass(frozen=True, slots=True)
class AdditionalSource:
    """Bind an instance to a pure port factory accepting its checkpoint reader."""

    instance: str
    upstream_workspace: str
    build: cabc.Callable[[Checkpoint], SourcePorts]

    def __post_init__(self) -> None:
        """Require a named source before creating any workers.

        Raises
        ------
        ValueError
            For example, an empty upstream workspace cannot scope a checkpoint.
        """
        if not self.instance or not self.upstream_workspace:
            message = "Source identity and workspace must be non-empty."
            raise ValueError(message)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SourceScope:
    """Bind one explicit lifecycle, catalogue operation and refresh policy."""

    lifecycle: SourceLifecycle
    options: CollectorOptions
    workspace_id: str
    instance: str
    refresh: RefreshPolicy
    reserve_peer_identities: (
        cabc.Callable[[CataloguePage, int], cabc.Awaitable[CataloguePage]] | None
    ) = None

    async def validate_or_reserve_catalogue(
        self, page: CataloguePage, generation: int
    ) -> CataloguePage:
        """Validate a primary page or reserve public IDs under the peer fence.

        Returns
        -------
        CataloguePage
            For example, primary validation preserves the original session IDs.
        """
        if self.reserve_peer_identities is not None:
            return await self.reserve_peer_identities(page, generation)
        page.require_workspace(self.workspace_id)
        return page

    @property
    def is_primary(self) -> bool:
        """Whether this source owns the shared catalogue and retained reads."""
        return owns_collector(self.instance)


def primary_scope(
    lifecycle: SourceLifecycle, options: CollectorOptions, workspace_id: str
) -> SourceScope:
    """Bind workspace validation before constructing any provider workers.

    Returns
    -------
    SourceScope
        For example, a single primary has untagged diagnostics.

    Raises
    ------
    ValueError
        When two workers would compete for one generation or exceed capacity.
    """
    sources = options.additional_sources
    names = {LEGACY_PROVIDER, *(item.instance for item in sources)}
    if len(names) != len(sources) + 1 or len(names) > MAX_SOURCES:
        message = "Configure at most four distinct collector instances."
        raise ValueError(message)

    return SourceScope(
        lifecycle=lifecycle,
        options=options,
        workspace_id=workspace_id,
        instance=LEGACY_PROVIDER,
        refresh=RefreshPolicy(
            asyncio.Semaphore(MAX_REFRESHES),
            RefreshDiagnostics(LEGACY_PROVIDER, tagged=bool(sources)),
            options.sleep or asyncio.sleep,
        ),
    )


def peer_scope(
    journal: ObservationJournal,
    source: AdditionalSource,
    options: CollectorOptions,
    slots: asyncio.Semaphore,
) -> SourceScope:
    """Use the same journal for the peer lifecycle and catalogue reservations.

    Returns
    -------
    SourceScope
        For example, a new peer shares refresh slots but owns its deadlines.
    """
    return SourceScope(
        lifecycle=journal,
        options=options,
        workspace_id=source.upstream_workspace,
        instance=source.instance,
        reserve_peer_identities=journal.reserve_catalogue_identities,
        refresh=RefreshPolicy(
            slots,
            RefreshDiagnostics(source.instance, tagged=True),
            options.sleep or asyncio.sleep,
        ),
    )


async def _drive(worker: collector.Collector, initial: CataloguePage | None) -> None:
    """Let a fenced worker retire without cancelling other providers."""
    try:
        await worker.run_source(initial)
    except SupersededGenerationError:
        return
    except SourceIdentityError:
        worker.scope.refresh.diagnostics.note("disabled")


async def supervise(
    primary: collector.Collector,
    initial: CataloguePage | None,
    build_worker: cabc.Callable[
        [collector.Collector, AdditionalSource], collector.Collector
    ],
) -> None:
    """Reap every source on shutdown, preserving single-observer exceptions.

    Each stream holds its own reserved slot for life. No disconnected
    observer holds a refresh permit while it is sleeping or reconnecting.
    """
    peers = [
        build_worker(primary, item) for item in primary.scope.options.additional_sources
    ]
    if not peers:
        await primary.run_source(initial)
        return
    async with asyncio.TaskGroup() as group:
        group.create_task(_drive(primary, initial))
        for peer in peers:
            group.create_task(_drive(peer, None))
