"""Compose bounded, independently reconnecting sources under one workspace lock.

The primary collector and its peers share MAX_SOURCES slots in total.
SourceSettings selects the peer factories. Each SourceScope directs
Collector.run_source to its own generation, readiness and checkpoint reader.
ObservationJournal fences peer writes while refresh permits limit the group.
"""

import asyncio
import dataclasses as dc
import typing as typ

from ishiban.observation_journal import SourceIdentityError, SupersededGenerationError
from ishiban.refresh_policy import refresh_outcome
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.source_policy import owns_collector
from ishiban.source_refresh import RefreshReports, RefreshRunner, RefreshSink

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import collector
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


type BackgroundLoader = cabc.Callable[
    [], cabc.Awaitable[list[tuple[str, frozenset[str]]]]
]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SourceSupervision:
    """Share supervision resources independently of provider adapter settings.

    For example, only the primary receives the retained background loader.
    A peer receives its assigned read budget and never spawns further peers.
    """

    additional_sources: tuple[AdditionalSource, ...] = ()
    read_budget: asyncio.Semaphore | None = None
    background_loader: BackgroundLoader | None = None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SourceSettings:
    """Share only pacing, GitHub eligibility and the attached refresh sources."""

    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep
    github: bool = True
    additional_sources: tuple[AdditionalSource, ...] = ()


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SourceScope:
    """Bind one explicit lifecycle, catalogue operation and refresh runner."""

    lifecycle: SourceLifecycle
    settings: SourceSettings
    workspace_id: str
    instance: str
    refresh: RefreshRunner
    cancellation_pending: cabc.Callable[[], bool]
    reserve_peer_identities: (
        cabc.Callable[[CataloguePage, int], cabc.Awaitable[CataloguePage]] | None
    ) = None

    def validate_catalogue(self, page: CataloguePage) -> None:
        """Reject foreign pages before any reservation or publication.

        For example, a valid peer page retains its upstream identities here.
        """
        page.require_workspace(self.workspace_id)

    @property
    def is_primary(self) -> bool:
        """Whether this source owns the shared catalogue and retained reads."""
        return owns_collector(self.instance)


def primary_scope(
    lifecycle: SourceLifecycle,
    settings: SourceSettings,
    workspace_id: str,
    cancellation_pending: cabc.Callable[[], bool],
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
    sources = settings.additional_sources
    names = {LEGACY_PROVIDER, *(item.instance for item in sources)}
    if len(names) != len(sources) + 1 or len(names) > MAX_SOURCES:
        message = "Configure at most four distinct collector instances."
        raise ValueError(message)

    return SourceScope(
        lifecycle=lifecycle,
        settings=settings,
        cancellation_pending=cancellation_pending,
        workspace_id=workspace_id,
        instance=LEGACY_PROVIDER,
        refresh=RefreshRunner(
            asyncio.Semaphore(MAX_REFRESHES),
            RefreshReports(RefreshSink(LEGACY_PROVIDER, tagged=bool(sources))),
            settings.sleep,
        ),
    )


def peer_scope(
    journal: ObservationJournal,
    source: AdditionalSource,
    primary: SourceScope,
) -> SourceScope:
    """Use the same journal for the peer lifecycle and catalogue reservations.

    Returns
    -------
    SourceScope
        For example, a new peer shares refresh slots but owns its deadlines.
    """
    return SourceScope(
        lifecycle=journal,
        settings=dc.replace(primary.settings, additional_sources=()),
        cancellation_pending=primary.cancellation_pending,
        workspace_id=source.upstream_workspace,
        instance=source.instance,
        reserve_peer_identities=journal.reserve_catalogue_identities,
        refresh=RefreshRunner(
            primary.refresh.slots,
            RefreshReports(RefreshSink(source.instance, tagged=True)),
            primary.settings.sleep,
        ),
    )


async def _drive(worker: collector.Collector, initial: CataloguePage | None) -> None:
    """Let a fenced worker retire without cancelling other providers."""
    try:
        await worker.run_source(initial)
    except SupersededGenerationError:
        return
    except SourceIdentityError:
        worker.scope.refresh.reports.failed(refresh_outcome("identity_conflict"))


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
    sources = primary.scope.settings.additional_sources
    peers = [build_worker(primary, item) for item in sources]
    if not peers:
        await primary.run_source(initial)
        return
    async with asyncio.TaskGroup() as group:
        group.create_task(_drive(primary, initial))
        for peer in peers:
            group.create_task(_drive(peer, None))
