"""Supervise a read-only observer with bounded retries and PR reconciliation.

``Collector(store, 'leynos').run()`` reconnects after source loss without
manufacturing turn outcomes.
"""

import asyncio
import functools
import typing as typ
from asyncio import sleep as _native_sweep_sleep

import msgspec

from ishiban import diagnostics
from ishiban.background_tasks import BackgroundTaskTracker, read_background_tasks
from ishiban.collector_catalogue import (
    CatalogueBuilder,
    cached_pull_requests,
    resolve_catalogue_entry,
)
from ishiban.collector_defaults import (
    SharedDefaultsStatus,
    SharedDefaultsSync,
    log_cache_outcomes,
)
from ishiban.collector_enrichment import EnrichmentCaches, read_catalogue_facts
from ishiban.collector_publication import CataloguePublication
from ishiban.collector_retry import (
    RefreshLoop,
    SourceHealth,
    ingest_with_retry,
    publish_health,
    record_source_loss,
    retry_lifecycle_write,
    source_tasks,
    stop_if_confirmed,
)
from ishiban.collector_wiring import CollectorOptions
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.github_pr import read_pull_requests
from ishiban.live_background_probe import LiveBackgroundSweeper
from ishiban.lody import read_catalogue
from ishiban.lody_observer import observer_lines
from ishiban.observer_backoff import ObserverBackoff
from ishiban.observer_diagnostics import (
    ObserverErrorRecorder,
    StoreHealth,
    UpstreamObserverError,
)
from ishiban.pr_identity import PR_URL
from ishiban.protocol import (
    MAX_LINE_BYTES,
    Catalogue,
    ProtocolError,
    StreamPosition,
    decode_event,
)
from ishiban.stale_active_reconciler import StaleActiveOptions, StaleActiveReconciler
from ishiban.storage.background_sources import stored_background_sources
from ishiban.storage.collector_boundary import storage_call
from ishiban.task_ownership import cancel_and_reap

logger = diagnostics.get_logger("ishiban.collector")
_OBSERVER_EXITED = "Observer exited; historical gaps cannot be replayed upstream."
_GENERATION_ERRORS = (OSError, TimeoutError, ValueError, msgspec.DecodeError)


async def _default_sleep(delay: float) -> None:
    """Sleep for ``delay`` seconds through the current asyncio implementation."""
    await asyncio.sleep(delay)


if typ.TYPE_CHECKING:
    from ishiban.background_tasks import BackgroundTaskLookup
    from ishiban.domain import CatalogueEntry, PullRequest, PullRequestStackFacts
    from ishiban.github_pr import GitHubTransport, PullRequestLookupResult
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.protocol import RawSession
    from ishiban.storage import Store


class Collector:
    """Own observer tasks, for example with ``CollectorOptions(github=False)``."""

    def __init__(
        self,
        store: Store,
        workspace: str,
        *,
        options: CollectorOptions | None = None,
    ) -> None:
        """Configure exactly one store and workspace without starting children."""
        selected = CollectorOptions() if options is None else options
        self.store = store
        self.workspace = workspace
        self.executable = selected.executable
        self.github = selected.github
        self.default_branch_cache = (
            DefaultBranchCache()
            if selected.default_branches is None
            else selected.default_branches
        )
        self.github_transport: GitHubTransport | None = selected.github_transport
        self._sleep = _default_sleep if selected.sleep is None else selected.sleep
        # Keep native cadence independent of the collector retry clock.
        self._live_sweep_sleep = selected.live_sweep_sleep or _native_sweep_sleep
        self.enrichment = EnrichmentCaches()
        self.background_tasks = selected.background_tracker or BackgroundTaskTracker()
        self._read_background = selected.background_reader or read_background_tasks
        sweeper_factory = selected.live_sweeper_factory or LiveBackgroundSweeper
        self.live_background = sweeper_factory(
            workspace, self.executable, self.background_tasks
        )
        self._catalogue_lock = self.live_background.publication_lock
        self.stale_active = StaleActiveReconciler(
            store,
            workspace,
            StaleActiveOptions(
                executable=self.executable, publication_lock=self._catalogue_lock
            ),
        )
        self.generation = 0

    @property
    def pr_cache(self) -> dict[str, PullRequest]:
        """The bounded process-local GitHub PR facts."""
        return self.enrichment.pr_cache

    @property
    def pr_stack_cache(self) -> dict[str, PullRequestStackFacts]:
        """The bounded process-local GitHub stack facts."""
        return self.enrichment.pr_stack_cache

    @property
    def enrichment_error(self) -> str | None:
        """The current bounded enrichment warning, if any."""
        return self.enrichment.enrichment_error

    @property
    def defaults_status(self) -> SharedDefaultsStatus:
        """The last shared default-branch synchronization outcome."""
        return self.enrichment.defaults_status

    async def reconcile(
        self,
        catalogue: Catalogue,
        *,
        background_tasks: BackgroundTaskLookup | None = None,
    ) -> None:
        """Merge explicit associations without deleting omitted sessions.

        Raises
        ------
        ProtocolError
            If the catalogue is from a different workspace.
        """
        if catalogue.workspace_id != self.store.workspace_id:
            message = "Catalogue belongs to a different workspace."
            raise ProtocolError(message)
        self.background_tasks.update(background_tasks)
        urls = [r.url for s in catalogue.sessions for r in s.pull_requests]
        enrich = functools.partial(self._enrich_prs, catalogue) if self.github else None
        sync = SharedDefaultsSync(
            self.store, self.default_branch_cache, urls, enrich, logger
        )
        self.enrichment.defaults_status = await sync.run()
        self.enrichment.retain(urls)
        await self.live_background.publish_catalogue(
            catalogue.sessions,
            CataloguePublication(
                catalogue,
                await read_catalogue_facts(self.store, catalogue),
                self._resolved_entry,
                lambda entry: self.store.catalogue(entry, self.generation),
            ).publish,
        )
        self.stale_active.note_catalogue(catalogue.sessions)
        log_cache_outcomes(self.default_branch_cache, logger=logger)

    async def _persist_catalogue_entry(self, entry: CatalogueEntry) -> bool:
        """Publish native evidence only against its current catalogue revision.

        Returns
        -------
        bool
            Whether the candidate still matched the current metadata.
        """
        if not self.live_background.is_current_metadata(entry):
            return False
        return await storage_call(self.store.native_provenance(entry, self.generation))

    def _resolved_entry(
        self,
        session: RawSession,
        persisted: PersistedCatalogueFacts | None,
    ) -> CatalogueEntry:
        """Build and resolve one session's catalogue entry from fresh facts.

        Returns
        -------
        CatalogueEntry
            The entry after target and per-PR fact retention.
        """
        prs = cached_pull_requests(session, self.pr_cache, self.default_branch_cache)
        previous_primary_url = persisted.primary_url if persisted is not None else None
        entry = CatalogueBuilder(
            stack_facts=self.pr_stack_cache,
            default_branch_cache=self.default_branch_cache,
            previous_primary_url=previous_primary_url,
        ).build(
            session,
            prs,
            background_task_sources=self.background_tasks.sources_for(session.id),
        )
        return resolve_catalogue_entry(persisted, entry)

    async def _enrich_prs(self, catalogue: Catalogue) -> None:
        """Refresh active and stale PR facts with bounded GitHub queries."""
        urls = sorted({
            pr.url
            for session in catalogue.sessions
            for pr in session.pull_requests
            if PR_URL.fullmatch(pr.url)
            and self.enrichment.needs_enrichment(pr, self.default_branch_cache)
        })
        self.enrichment.remember(
            await self._lookup_pull_requests(urls), self.default_branch_cache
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

    async def run(self, initial: Catalogue | None = None) -> None:
        """Observe with bounded retries, retaining state and recording source loss."""
        backoff = ObserverBackoff()
        has_confirmed_generation = False
        try:
            while True:
                has_confirmed_generation = False
                self.generation = await retry_lifecycle_write(
                    "generation", self.store.begin_generation, self._sleep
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
            await stop_if_confirmed(
                self.store,
                self.generation,
                has_confirmed_generation=has_confirmed_generation,
            )

    async def _observe_generation(
        self, catalogue: Catalogue | None, backoff: ObserverBackoff
    ) -> str | None:
        """Follow one acknowledged generation and persist source loss.

        ``backoff.stop`` freezes the healthy lifetime at every exit, before
        persistence, so a storage retry cannot count it as healthy.

        Returns
        -------
        str or None
            Lody's refusal when an error record preceded the exit, else None.
        """
        try:
            await self._follow(catalogue)
        except _GENERATION_ERRORS as error:
            backoff.stop()  # before persistence, which may stall
            await record_source_loss(self.store, self.generation, error, self._sleep)
            return str(error) if isinstance(error, UpstreamObserverError) else None
        else:
            return None
        finally:
            backoff.stop()  # covers a clean return and any other exit

    def _source_tasks(
        self, initial: Catalogue | None, health: SourceHealth
    ) -> list[asyncio.Task[None]]:
        """Start this generation's refresh, sweep and stale-active tasks.

        Returns
        -------
        list[asyncio.Task[None]]
            Tasks to reap with ``cancel_and_reap``.
        """
        return [
            *source_tasks(
                refresh=functools.partial(
                    self._refresh, initial, start_immediately=True, health=health
                ),
                sweeper=self.live_background,
                persist_entry=self._persist_catalogue_entry,
                sweep_sleep=self._live_sweep_sleep,
            ),
            asyncio.create_task(self.stale_active.run_forever(lambda: self.generation)),
        ]

    async def _follow(self, initial: Catalogue | None = None) -> None:
        """Attach one workspace observer and a periodic catalogue refresher.

        The observer's end is always an error: ``UpstreamObserverError`` when
        Lody reported an error record first, else a plain ``ProtocolError``.
        """
        owned_tasks: list[asyncio.Task[None]] = []
        health = SourceHealth(state="connecting")
        try:
            async with observer_lines(
                self.workspace,
                executable=self.executable,
                max_line_bytes=MAX_LINE_BYTES,
            ) as lines:
                position = StreamPosition()
                diagnostics = ObserverErrorRecorder(
                    StoreHealth(self.store, self.generation), self.generation
                )
                try:
                    async for line in lines:
                        if await diagnostics.consume(line, state=health.report().state):
                            continue
                        event = decode_event(line, self.store.workspace_id, position)
                        await ingest_with_retry(
                            self.store,
                            (event, line),
                            generation=self.generation,
                            sleep=self._sleep,
                        )
                        if event.type == "ready" and not owned_tasks:
                            health.state = "catalogue_ready"
                            owned_tasks = self._source_tasks(initial, health)
                except (*_GENERATION_ERRORS, ProtocolError) as e:
                    # A failure after a diagnostic keeps Lody's headline.
                    raise diagnostics.exit_error(str(e)) from e
                raise diagnostics.exit_error(_OBSERVER_EXITED)  # EOF
        finally:
            await cancel_and_reap(owned_tasks)

    async def _refresh(
        self,
        initial: Catalogue | None = None,
        *,
        start_immediately: bool = False,
        health: SourceHealth | None = None,
    ) -> None:
        """Refresh with bounded storage retries; ``health`` selects each write."""
        holder = SourceHealth() if health is None else health
        await RefreshLoop(
            self.store,
            self.generation,
            functools.partial(self._refresh_once, health=holder),
            self._sleep,
            holder,
        ).run(initial, start_immediately=start_immediately)

    async def _refresh_once(
        self, catalogue: Catalogue | None = None, *, health: SourceHealth | None = None
    ) -> None:
        """Apply one catalogue read, preserving a live observer on failure.

        The ``following`` write precedes promotion, so a storage fault leaves
        the holder ``catalogue_ready``.
        """
        holder = SourceHealth() if health is None else health
        try:
            if not self.background_tasks.is_hydrated:
                self.background_tasks.hydrate_from_sources(
                    stored_background_sources(await storage_call(self.store.snapshot()))
                )
            current = catalogue or await read_catalogue(self.workspace, self.executable)
            background_tasks = None
            if current.sessions:
                background_tasks = await self._read_background(
                    self.workspace,
                    self.executable,
                    schedule_scan=self.background_tasks.schedule_scan,
                    known_session_ids=frozenset(
                        session.id for session in current.sessions
                    ),
                )
            await self.reconcile(current, background_tasks=background_tasks)
            warning = self.enrichment_error
        except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
            warning = "Catalogue refresh unavailable; associations may be stale."
        await publish_health(
            self.store, self.generation, holder.completed_report(warning)
        )
        holder.promote()
