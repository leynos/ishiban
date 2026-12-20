"""Compose bounded, independently reconnecting sources under one workspace lock.

The primary collector and its peers share MAX_SOURCES slots in total.
CollectorOptions supplies the adapter factories. Each SourceScope directs
Collector.run_source to its own generation, readiness and checkpoint reader.
ObservationJournal fences peer writes while refresh permits limit the group.
"""

import asyncio
import dataclasses as dc
import typing as typ

from ishiban.observation import ProtocolError
from ishiban.observation_journal import SourceIdentityError, SupersededGenerationError
from ishiban.session_registry import LEGACY_PROVIDER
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


@dc.dataclass(slots=True)
class SourceScope:
    """Own a single stream and one queued refresh at a time per provider."""

    primary: SourceLifecycle
    options: CollectorOptions
    workspace_id: str
    journal: ObservationJournal | None = None
    refresh_slots: asyncio.Semaphore = dc.field(
        default_factory=lambda: asyncio.Semaphore(MAX_REFRESHES)
    )

    instance: str = LEGACY_PROVIDER
    refresh: RefreshPolicy = dc.field(init=False)

    def __post_init__(self) -> None:
        """Reject duplicate identities or an unbounded number of observers.

        Raises
        ------
        ValueError
            For example, two workers must never compete for one generation.
        """
        sources = self.options.additional_sources
        names = {LEGACY_PROVIDER, *(item.instance for item in sources)}
        if len(names) != len(sources) + 1 or len(names) > MAX_SOURCES:
            message = "Configure at most four distinct collector instances."
            raise ValueError(message)
        self.refresh = RefreshPolicy(
            self.refresh_slots,
            RefreshDiagnostics(
                self.instance, tagged=self.journal is not None or bool(sources)
            ),
            self.options.sleep or asyncio.sleep,
        )

    @property
    def lifecycle(self) -> SourceLifecycle:
        """Select the generation, health and publication owner for all retries."""
        return self.primary if self.journal is None else self.journal

    def failure(self, error: Exception) -> Exception:
        """Avoid labelling another provider's transport failure as Lody.

        Returns
        -------
        Exception
            For example, preserve sanitized diagnostics but omit host details.
        """
        if self.journal is None or isinstance(error, ProtocolError):
            return error
        return ProtocolError(f"Source failure ({type(error).__name__}). Reconnecting.")

    async def prepare_catalogue(
        self, page: CataloguePage, generation: int
    ) -> CataloguePage:
        """Validate the primary workspace or reserve peer identities before reads.

        Returns
        -------
        CataloguePage
            For example, a local child and parent both receive public IDs.
        """
        if self.journal is None:
            page.require_workspace(self.workspace_id)
            return page
        return await self.journal.reserve_catalogue_identities(page, generation)

    @staticmethod
    async def _drive(
        worker: collector.Collector, initial: CataloguePage | None
    ) -> None:
        """Let a fenced worker retire without cancelling other providers."""
        try:
            await worker.run_source(initial)
        except SupersededGenerationError:
            return
        except SourceIdentityError:
            worker.scope.refresh.diagnostics.note("disabled")

    async def supervise(
        self,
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
            build_worker(primary, item) for item in self.options.additional_sources
        ]
        if not peers:
            await primary.run_source(initial)
            return
        async with asyncio.TaskGroup() as group:
            group.create_task(self._drive(primary, initial))
            for peer in peers:
                group.create_task(self._drive(peer, None))
