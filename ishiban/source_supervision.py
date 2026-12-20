"""Compose bounded, independently reconnecting sources under one workspace lock.

The primary collector and its peers share MAX_SOURCES slots in total.
CollectorOptions supplies the adapter factories. Each SourceScope directs
Collector.run_source to its own generation, readiness and checkpoint reader.
ObservationJournal fences peer writes while refresh permits limit the group.
"""

import asyncio
import dataclasses as dc
import functools
import typing as typ
from time import monotonic

from ishiban import diagnostics
from ishiban.collector_retry import CATALOGUE_INTERVAL_SECONDS, retry_lifecycle_write
from ishiban.collector_wiring import CollectorOptions
from ishiban.observation import ProtocolError
from ishiban.observation_journal import SourceIdentityError, SupersededGenerationError
from ishiban.session_registry import LEGACY_PROVIDER, SessionIdentityConflictError
from ishiban.storage.background_sources import stored_background_sources
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import collector, collector_retry
    from ishiban.background_tasks import BackgroundTaskLookup
    from ishiban.observation import CataloguePage, SourcePorts
    from ishiban.observation_journal import ObservationJournal
    from ishiban.storage import Store

LOGGER = diagnostics.get_logger("ishiban.collector")
REFRESH_TIMEOUT_SECONDS = 120.0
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

    store: Store
    options: CollectorOptions
    journal: ObservationJournal | None = None
    upstream: str | None = None
    refresh_slots: asyncio.Semaphore = dc.field(
        default_factory=lambda: asyncio.Semaphore(MAX_REFRESHES)
    )

    instance: str = LEGACY_PROVIDER
    _counts: dict[str, int] = dc.field(
        default_factory=lambda: dict.fromkeys(
            ("timeout", "unavailable", "deferred", "disabled"), 0
        ),
        init=False,
    )
    _reported_deferrals: int = dc.field(default=0, init=False)
    _next_refusal_poll: float = dc.field(default=0.0, init=False)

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

    @property
    def log_suffix(self) -> str:
        """Distinguish concurrent sources without exposing instance names."""
        if self.journal is None and not self.options.additional_sources:
            return ""
        return f" provider_tag={diagnostics.identity_tag(self.instance)}"

    def outcome_counts(self) -> dict[str, int]:
        """Expose a copy of the worker's bounded, fixed-label refresh counters.

        Returns
        -------
        dict[str, int]
            For example, source.refresh.deferred counts delayed refusal polls.
        """
        return {
            "source.refresh.timeout": self._counts["timeout"],
            "source.refresh.unavailable": self._counts["unavailable"],
            "source.refresh.deferred": self._counts["deferred"],
            "source.refresh.disabled": self._counts["disabled"],
        }

    def _note(
        self, outcome: typ.Literal["timeout", "unavailable", "deferred", "disabled"]
    ) -> None:
        """Count each outcome once without logging routine refusal polling."""
        self._counts[outcome] = min(self._counts[outcome] + 1, 2_147_483_647)
        if outcome != "deferred":
            tag = diagnostics.identity_tag(self.instance)
            LOGGER.warning(
                f"operation=source.refresh category={outcome} provider_tag={tag}"
            )

    def _report_deferrals(self) -> None:
        """Summarize interrupted waits once when a refresh gains admission."""
        total = self.outcome_counts()["source.refresh.deferred"]
        if total > self._reported_deferrals:
            self._reported_deferrals = total
            tag = diagnostics.identity_tag(self.instance)
            LOGGER.warning(
                f"operation=source.refresh category=deferrals provider_tag={tag} "
                f"total={total}"
            )

    @property
    def lifecycle(self) -> Store | ObservationJournal:
        """Select the generation, health and publication owner for all retries."""
        return self.store if self.journal is None else self.journal

    @property
    def workspace_id(self) -> str:
        """The workspace to validate before accepting provider records."""
        return self.upstream or self.store.workspace_id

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

    async def reserve_catalogue_identities(
        self, page: CataloguePage, generation: int
    ) -> CataloguePage:
        """Reserve peer identities before reading retained catalogue facts.

        Returns
        -------
        CataloguePage
            For example, a local child and parent both receive public IDs.
        """
        if self.journal is None:
            page.require_workspace(self.store.workspace_id)
            return page
        return await storage_call(
            self.journal.reserve_catalogue_identities(page, generation)
        )

    def _worker(
        self, primary: collector.Collector, source: AdditionalSource
    ) -> collector.Collector:
        """Give one provider its own loop, caches, generation and diagnostics.

        Returns
        -------
        collector.Collector
            For example, a local provider never receives default CLI readers.
        """
        journal = self.store.journal(
            source.instance, upstream_workspace=source.upstream_workspace
        )

        async def checkpoint(stream: str) -> int | None:
            """Retry only the affected source when resume storage is busy.

            Returns
            -------
            int or None
                For example, a previously unseen stream has no resume position.
            """
            return await retry_lifecycle_write(
                "checkpoint",
                functools.partial(journal.checkpoint, stream),
                self.options.sleep or asyncio.sleep,
            )

        key = (source.instance, source.upstream_workspace)
        readers = self.options.provider_readers.get(key)
        options = CollectorOptions(
            provider_readers={} if readers is None else {key: readers},
            read_budget=primary.source_budgets.get(
                source.instance, primary.lody_semaphore
            ),
            live_sweep_sleep=self.options.live_sweep_sleep,
            github=self.options.github,
            github_transport=self.options.github_transport,
            sleep=self.options.sleep,
            source_ports=source.build(checkpoint),
            auxiliary_tasks=self.options.auxiliary_tasks,
        )
        scope = SourceScope(
            self.store,
            options,
            journal,
            source.upstream_workspace,
            self.refresh_slots,
            source.instance,
        )
        return type(primary)(
            self.store, source.upstream_workspace, options=options, scope=scope
        )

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
            worker.scope._note("disabled")

    async def supervise(
        self, primary: collector.Collector, initial: CataloguePage | None
    ) -> None:
        """Reap every source on shutdown, preserving single-observer exceptions.

        Each stream holds its own reserved slot for life. No disconnected
        observer holds a refresh permit while it is sleeping or reconnecting.
        """
        peers = [
            self._worker(primary, item) for item in self.options.additional_sources
        ]
        if not peers:
            await primary.run_source(initial)
            return
        async with asyncio.TaskGroup() as group:
            group.create_task(self._drive(primary, initial))
            for peer in peers:
                group.create_task(self._drive(peer, None))

    @staticmethod
    async def _background(
        worker: collector.Collector, page: CataloguePage
    ) -> BackgroundTaskLookup | None:
        """Limit native probes to complete, non-empty Lody catalogues.

        Returns
        -------
        BackgroundTaskLookup or None
            For example, a refused source retains its last-known evidence.
        """
        if worker.read_background is None or not all((page.complete, page.sessions)):
            return None
        return await worker.read_background(
            schedule_scan=worker.background_tasks.schedule_scan,
            known_session_ids=frozenset(session.id for session in page.sessions),
        )

    async def refresh(
        self,
        worker: collector.Collector,
        initial: CataloguePage | None,
        health: collector_retry.SourceHealth,
    ) -> str | None:
        """Pace refused reads outside the shared refresh budget.

        Returns
        -------
        str or None
            For example, report an expired refresh only after its cooperative
            cancellation has released resources, including any Cuprum reap.
        """
        blocked = health.blocked is not None
        if blocked:
            remaining = self._next_refusal_poll - monotonic()
            if remaining > 0:
                self._note("deferred")
                await (self.options.sleep or asyncio.sleep)(remaining)
        async with self.refresh_slots:
            self._report_deferrals()
            if blocked:
                # A reconnect can cancel this poll before it finishes.
                self._next_refusal_poll = monotonic() + CATALOGUE_INTERVAL_SECONDS
            try:
                async with asyncio.timeout(REFRESH_TIMEOUT_SECONDS):
                    return await self._refresh(worker, initial, health)
            except TimeoutError:
                self._note("timeout")
                return "Catalogue refresh timed out. Associations may be stale."

    async def _refresh(
        self,
        worker: collector.Collector,
        initial: CataloguePage | None,
        health: collector_retry.SourceHealth,
    ) -> str | None:
        """Keep a refused source on catalogue-only polling until the next ready.

        Returns
        -------
        str or None
            For example, an incomplete page leaves a bounded warning.
        """
        try:
            if (
                worker.read_background is not None
                and not worker.background_tasks.is_hydrated
            ):
                worker.background_tasks.hydrate_from_sources(
                    stored_background_sources(await storage_call(self.store.snapshot()))
                )
            page = initial or await worker.ports.catalogue.discover()
            page.require_workspace(self.workspace_id)
            if health.blocked is not None:
                page = dc.replace(page, complete=False)
            background = await self._background(worker, page)
            await worker.reconcile(page, background_tasks=background)
        except OSError, ProtocolError, SessionIdentityConflictError:
            self._note("unavailable")
            return "Catalogue refresh unavailable; associations may be stale."
        return (
            worker.enrichment.enrichment_error
            if page.complete
            else "Catalogue incomplete; associations may be stale."
        )
