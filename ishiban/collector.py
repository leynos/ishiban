"""Supervise a read-only observer with bounded retries and PR reconciliation.

Coordinate observation ports, owner-routed sweeps and catalogue publication.
"""

import asyncio
import functools
import typing as typ
from asyncio import sleep as _native_sweep_sleep

from ishiban import collector_retry as retry
from ishiban import collector_wiring, diagnostics
from ishiban.background_tasks import read_background_tasks
from ishiban.collector_catalogue import SessionEvidence, resolve_session_entry
from ishiban.collector_defaults import SharedDefaultsSync, log_cache_outcomes
from ishiban.collector_enrichment import (
    EnrichmentCaches,
    enrich_pull_requests,
    read_catalogue_facts,
)
from ishiban.collector_publication import CataloguePublication, sweep_publication
from ishiban.collector_retry import SourceHealth, ingest_with_retry, source_tasks
from ishiban.collector_wiring import CollectorOptions, CollectorResources
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.enrichment_readers import ExecutorOwnedReaderPorts, provider_only_readers
from ishiban.github_pr import read_pull_requests
from ishiban.live_background_probe import idle_catalogue_rows
from ishiban.observation import SourceDiagnostic
from ishiban.observer_backoff import ObserverBackoff
from ishiban.observer_diagnostics import (
    ObserverErrorRecorder,
    StoreHealth,
    UpstreamObserverError,
)
from ishiban.source_supervision import SourceScope
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.journal_writer import journal_envelope
from ishiban.task_ownership import cancel_and_reap, observed_task, source_read_scope

logger = diagnostics.get_logger("ishiban.collector")
_OBSERVER_EXITED = "Observer exited; historical gaps cannot be replayed upstream."
_GENERATION_ERRORS = (OSError, TimeoutError, ValueError)


async def _default_sleep(delay: float) -> None:
    """Sleep through the module's asyncio, which tests patch for determinism."""
    await asyncio.sleep(delay)


if typ.TYPE_CHECKING:
    from ishiban.background_tasks import BackgroundTaskLookup
    from ishiban.collector_publication import SweepPublication
    from ishiban.domain import CatalogueEntry, NativeUpdate
    from ishiban.github_pr import GitHubTransport, PullRequestLookupResult
    from ishiban.observation import CataloguePage, DiscoveredSession
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.storage import Store


class Collector:
    """Own observer tasks, for example with ``CollectorOptions(github=False)``."""

    def __init__(
        self,
        store: Store,
        workspace: str,
        *,
        options: CollectorOptions | None = None,
        scope: SourceScope | None = None,
    ) -> None:
        """Configure exactly one store and workspace without starting children."""
        selected = CollectorOptions() if options is None else options
        self.store = store
        if scope is None:
            self.scope = SourceScope(store, selected)
        else:
            self.scope = scope
        self.ports = collector_wiring.source_ports(selected, workspace)
        self._auxiliary_tasks = selected.auxiliary_tasks
        self._uses_lody = selected.source_ports is None
        self.github = selected.github
        self.default_branch_cache = selected.default_branches or DefaultBranchCache()
        self.github_transport: GitHubTransport | None = selected.github_transport
        self._sleep = _default_sleep if selected.sleep is None else selected.sleep
        self._live_sweep_sleep = selected.live_sweep_sleep or _native_sweep_sleep
        self.enrichment = EnrichmentCaches()
        shared = CollectorResources(workspace, selected, read_background_tasks)
        readers = collector_wiring.CollectorReaders(store, workspace, selected, shared)
        self.lody_semaphore = shared.lody_semaphore
        self.source_budgets = shared.source_budgets
        self.background_tasks = shared.background_tasks
        self.read_background = shared.read_background
        self.live_background = readers.live_background
        self.stale_active = readers.stale_active
        self.activity_enrichment = readers.activity_enrichment
        self.generation = 0

    async def reconcile(
        self,
        catalogue: CataloguePage,
        *,
        background_tasks: BackgroundTaskLookup | None = None,
    ) -> None:
        """Merge explicit associations without deleting omitted sessions.

        For example, partial discovery fences reads for the rows it publishes.
        """
        catalogue = await self.scope.reserve_catalogue_identities(
            catalogue, self.generation
        )
        if not catalogue.complete:
            await self._publish_partial(catalogue)
            return
        urls = [r.url for s in catalogue.sessions for r in s.pull_requests]
        enrich = functools.partial(self._enrich_prs, catalogue) if self.github else None
        sync = SharedDefaultsSync(
            self.store, self.default_branch_cache, urls, enrich, logger
        )
        self.enrichment.defaults_status = await sync.run()
        self.enrichment.retain(urls)
        load = functools.partial(
            sweep_publication,
            self._publication(catalogue, background_tasks),
            self.live_background.owner_reads if self.scope.journal is None else None,
        )
        await self.live_background.publish_catalogue(
            load,
            after_publish=self._notify_readers,
            after_failure=self.stale_active.invalidate_catalogue,
        )

    def _notify_readers(self, schedule: SweepPublication) -> None:
        """Wake readers under lock, with stale repair only for primary rows."""
        rows = schedule.publication.catalogue.sessions
        self.stale_active.note_catalogue(idle_catalogue_rows(rows))
        self.activity_enrichment.replace_catalogue(schedule.sessions)
        log_cache_outcomes(self.default_branch_cache, logger=logger)

    async def _publish_partial(self, catalogue: CataloguePage) -> None:
        """Fence touched rows before writing, preserving omitted sweep members."""
        logger.warning(
            "operation=catalogue.publish_partial "
            f"session_count={len(catalogue.sessions)} incomplete=true"
        )
        if not catalogue.sessions:
            return
        publication = self._publication(catalogue)
        touched = frozenset(row.id for row in catalogue.sessions)
        async with self.live_background.publication_scope():
            self.live_background.exclude_partial(touched)
            self.stale_active.invalidate_sessions(touched)
            await publication.publish()
            self.activity_enrichment.note_partial_catalogue(catalogue.sessions)

    def _publication(
        self, catalogue: CataloguePage, proposed: BackgroundTaskLookup | None = None
    ) -> CataloguePublication:
        """Defer retained facts and proposed membership to locked publication.

        Returns
        -------
        CataloguePublication
            Prepared publication for a complete or partial page.
        """
        return CataloguePublication(
            catalogue,
            functools.partial(read_catalogue_facts, self.store, catalogue),
            self._resolved_entry,
            lambda entry: self.scope.lifecycle.catalogue(entry, self.generation),
            on_interrupted=self.activity_enrichment.note_partial_catalogue,
            proposed=proposed,
        )

    async def _persist_catalogue_entry(self, update: NativeUpdate) -> bool:
        """Publish native evidence only against its current catalogue revision.

        Returns
        -------
        bool
            Whether the candidate matched current metadata.
        """
        if not self.live_background.is_current_metadata(update.entry):
            return False
        return await storage_call(self.store.native_provenance(update, self.generation))

    def _resolved_entry(
        self,
        session: DiscoveredSession,
        persisted: PersistedCatalogueFacts | None,
        proposed: BackgroundTaskLookup | None = None,
    ) -> CatalogueEntry:
        """Build and resolve one session entry after fact retention.

        Returns
        -------
        CatalogueEntry
            The entry after target and per-PR fact retention.
        """
        sources = self.background_tasks.sources_for(session.id, proposed)
        return resolve_session_entry(
            session,
            persisted,
            SessionEvidence(
                self.enrichment.pr_cache,
                self.enrichment.pr_stack_cache,
                self.default_branch_cache,
            ),
            background_task_sources=sources,
        )

    async def _enrich_prs(self, catalogue: CataloguePage) -> None:
        """Refresh active and stale PR facts with bounded GitHub queries."""
        await enrich_pull_requests(
            catalogue,
            caches=self.enrichment,
            default_branches=self.default_branch_cache,
            lookup=self._lookup_pull_requests,
        )

    async def _lookup_pull_requests(self, urls: list[str]) -> PullRequestLookupResult:
        """Read PR facts through the cache-aware adapter.

        Returns
        -------
        PullRequestLookupResult
            Cached facts and the partial-result marker.
        """
        return await read_pull_requests(
            urls,
            default_branches=self.default_branch_cache,
            transport=self.github_transport,
        )

    async def run(self, initial: CataloguePage | None = None) -> None:
        """Observe with bounded retries, retaining state and recording source loss."""
        await self.scope.supervise(self, initial)

    async def run_source(self, initial: CataloguePage | None) -> None:
        """Reconnect this instance without advancing a neighbour's generation."""
        backoff = ObserverBackoff()
        backoff.is_lody = self._uses_lody
        backoff.log_suffix = self.scope.log_suffix
        has_confirmed_generation = False
        try:
            while True:
                has_confirmed_generation = False
                self.generation = await retry.retry_lifecycle_write(
                    "generation", self.scope.lifecycle.begin_generation, self._sleep
                )
                has_confirmed_generation = True
                catalogue, initial = initial, None
                backoff.start()
                refusal = await self._observe_generation(catalogue, backoff)
                delay = backoff.after_exit(is_upstream_failure=refusal is not None)
                # A refusal polls source tasks under a ``disconnected`` holder.
                tasks = (
                    []
                    if refusal is None
                    else self._source_tasks(None, SourceHealth.blocked_by(refusal))
                )
                try:
                    await self._sleep(delay)
                finally:
                    await cancel_and_reap(tasks)
        finally:
            await retry.stop_if_confirmed(
                self.scope.lifecycle,
                self.generation,
                has_confirmed_generation=has_confirmed_generation,
            )

    async def _observe_generation(
        self, catalogue: CataloguePage | None, backoff: ObserverBackoff
    ) -> str | None:
        """Follow one generation; ``backoff.stop`` runs before persistence.

        Returns
        -------
        str or None
            Lody's refusal after an error record, else None.
        """
        try:
            await self._follow(catalogue)
        except _GENERATION_ERRORS as error:
            backoff.stop()  # before persistence, which may stall
            failure = self.scope.failure(error)
            await retry.record_source_loss(
                self.scope.lifecycle, self.generation, failure, self._sleep
            )
            return str(error) if isinstance(error, UpstreamObserverError) else None
        else:
            return None
        finally:
            backoff.stop()  # covers a clean return and any other exit

    def _source_tasks(
        self, initial: CataloguePage | None, health: SourceHealth
    ) -> list[asyncio.Task[None]]:
        """Start this generation's refresh, sweep and enrichment tasks.

        Returns
        -------
        list[asyncio.Task[None]]
            Tasks to reap with ``cancel_and_reap``.
        """
        refresh = functools.partial(
            self._refresh, initial, start_immediately=True, health=health
        )
        legacy = self._uses_lody
        peers = self.live_background.owner_reads
        has_readers = legacy or bool(peers and peers.providers)
        enabled = self._auxiliary_tasks and has_readers
        if health.blocked is not None or not enabled:
            return [asyncio.create_task(refresh())]
        tasks = source_tasks(
            refresh=refresh,
            sweeper=self.live_background,
            persist_entry=self._persist_catalogue_entry,
            sweep_sleep=self._live_sweep_sleep,
        )
        if legacy:
            stale = self.stale_active.run_forever(lambda: self.generation)
            tasks.append(observed_task(stale, "stale_active"))
        readers = ExecutorOwnedReaderPorts() if legacy else provider_only_readers()
        enrich = self.activity_enrichment.run_forever(
            lambda: self.generation, readers=readers
        )
        return [*tasks, observed_task(enrich, "activity_enrichment")]

    @source_read_scope()
    async def _follow(self, initial: CataloguePage | None = None) -> None:
        """Retain refusal evidence across stream failure, EOF and teardown."""
        owned_tasks: list[asyncio.Task[None]] = []
        generation = self.generation
        health = SourceHealth(state="connecting")
        diagnostics = ObserverErrorRecorder(
            StoreHealth(self.scope.lifecycle, generation),
            generation,
            log_suffix=self.scope.log_suffix,
        )
        try:
            async with self.ports.observation(self.scope.workspace_id) as records:
                async for record in records:
                    if isinstance(record, SourceDiagnostic):
                        await diagnostics.record_summary(
                            record.summary, state=health.report().state
                        )
                        continue
                    write = functools.partial(
                        self.scope.lifecycle.ingest,
                        journal_envelope(record.event),
                        generation,
                        raw=record.provenance,
                    )
                    await ingest_with_retry(write, self._sleep)
                    if record.event.type == "ready" and not owned_tasks:
                        health.state = "catalogue_ready"
                        owned_tasks = self._source_tasks(initial, health)
        except _GENERATION_ERRORS as error:
            raise diagnostics.log_source_failure(error) from error
        else:
            message = _OBSERVER_EXITED if self._uses_lody else "Observer exited."
            raise diagnostics.exit_error(message)
        finally:
            await cancel_and_reap(owned_tasks)

    async def _refresh(
        self,
        initial: CataloguePage | None = None,
        *,
        start_immediately: bool = False,
        health: SourceHealth | None = None,
    ) -> None:
        """Refresh with bounded storage retries; ``health`` selects writes."""
        holder = SourceHealth() if health is None else health
        await retry.RefreshLoop(
            self.scope.lifecycle,
            self.generation,
            functools.partial(self._refresh_once, health=holder),
            self._sleep,
            holder,
        ).run(initial, start_immediately=start_immediately)

    async def _refresh_once(
        self,
        catalogue: CataloguePage | None = None,
        *,
        health: SourceHealth | None = None,
    ) -> None:
        """Write following before promotion so a fault retains catalogue_ready."""
        holder = SourceHealth() if health is None else health
        warning = await self.scope.refresh(self, catalogue, holder)
        await retry.publish_health(
            self.scope.lifecycle, self.generation, holder.completed_report(warning)
        )
        holder.promote()
