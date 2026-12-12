"""Supervise a read-only observer with bounded retries and PR reconciliation.

``Collector(store, 'leynos').run()`` reconnects after source loss without
manufacturing turn outcomes.
"""

import asyncio
import functools
import logging
import typing as typ
from asyncio import sleep as _native_sweep_sleep

import msgspec

from ishiban.activity_enrichment import CollectorEnricher, make_lody_semaphore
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
    ingest_with_retry,
    record_source_loss,
    retry_lifecycle_write,
    run_live_sweeps,
    stop_if_confirmed,
)
from ishiban.collector_wiring import CollectorOptions
from ishiban.collector_wiring import collector_lock as collector_lock
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.github_pr import read_pull_requests
from ishiban.live_background_probe import LiveBackgroundSweeper
from ishiban.lody import read_catalogue
from ishiban.lody_observer import observer_lines
from ishiban.observer_backoff import ObserverBackoff
from ishiban.observer_diagnostics import ObserverErrorRecorder, UpstreamObserverError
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

logger = logging.getLogger(__name__)
_OBSERVER_EXITED = "Observer exited; historical gaps cannot be replayed upstream."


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
        self.lody_semaphore = make_lody_semaphore()
        self.background_tasks = selected.background_tracker or BackgroundTaskTracker()
        self._read_background = selected.background_reader or read_background_tasks
        sweeper_factory = selected.live_sweeper_factory or LiveBackgroundSweeper
        self.live_background = sweeper_factory(
            workspace, self.executable, self.background_tasks
        )
        self.live_background.semaphore = self.lody_semaphore
        self.stale_active = StaleActiveReconciler(
            store,
            workspace,
            StaleActiveOptions(
                executable=self.executable,
                publication_scope=self.live_background.publication_scope,
            ),
        )
        self.stale_active.reader.semaphore = self.lody_semaphore
        self.activity_enrichment = CollectorEnricher(store, workspace, self.executable)
        self.activity_enrichment.semaphore = self.lody_semaphore
        self.generation = 0
        # Set only while Lody refuses the observer, so refreshes stay disconnected.
        self._refusal: str | None = None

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

        For example, a failed title lookup preserves previous known PR titles.
        Catalogue writes may raise ``StorageUnavailableError`` when storage is
        unavailable; shared-default synchronization reports its own status.

        Raises
        ------
        ProtocolError
            If the catalogue is from a different workspace.
        """
        if catalogue.workspace_id != self.store.workspace_id:
            message = "Catalogue belongs to a different workspace."
            raise ProtocolError(message)
        self.background_tasks.update(background_tasks)
        urls = [
            record.url
            for session in catalogue.sessions
            for record in session.pull_requests
        ]
        sync = SharedDefaultsSync(
            self.store,
            self.default_branch_cache,
            urls,
            functools.partial(self._enrich_prs, catalogue) if self.github else None,
            logger,
        )
        self.enrichment.defaults_status = await sync.run()
        self.enrichment.retain(urls)
        facts = await read_catalogue_facts(self.store, catalogue)
        await self.live_background.publish_catalogue(
            catalogue.sessions,
            CataloguePublication(
                catalogue,
                facts,
                self._resolved_entry,
                lambda entry: self.store.catalogue(entry, self.generation),
            ).publish,
            after_publish=lambda: self._notify_readers(catalogue.sessions),
        )

    def _notify_readers(self, sessions):
        self.stale_active.note_catalogue(sessions)
        self.activity_enrichment.note_catalogue(sessions)
        log_cache_outcomes(self.default_branch_cache, logger=logger)

    async def _persist_catalogue_entry(self, entry: CatalogueEntry) -> bool:
        """Publish native evidence only against its current catalogue revision.

        Returns
        -------
        bool
            Whether the candidate still matched the current catalogue metadata.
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
            Cached GitHub PR facts and the partial-result marker.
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
                catalogue = initial
                initial = None
                backoff.start()
                refusal = await self._observe_generation(catalogue)
                delay = backoff.after_exit(is_upstream_failure=refusal is not None)
                await self._wait_to_reconnect(delay, refusal)
        finally:
            await stop_if_confirmed(
                self.store,
                self.generation,
                has_confirmed_generation=has_confirmed_generation,
            )

    async def _observe_generation(self, catalogue: Catalogue | None) -> str | None:
        """Follow one acknowledged generation and persist source loss.

        For example, an observer exit records disconnected health before the
        next generation starts.

        Returns
        -------
        str or None
            Lody's refusal when an error record preceded the exit, otherwise None.
        """
        try:
            await self._follow(catalogue)
        except (OSError, TimeoutError, ValueError, msgspec.DecodeError) as error:
            await record_source_loss(self.store, self.generation, error, self._sleep)
            return str(error) if isinstance(error, UpstreamObserverError) else None
        return None

    async def _wait_to_reconnect(self, delay: float, refusal: str | None) -> None:
        """Wait out a backoff; a refusal keeps the source tasks polling until then."""
        self._refusal = refusal
        tasks = [] if refusal is None else self._source_tasks(None)
        try:
            await self._sleep(delay)
        finally:
            await cancel_and_reap(tasks)
            self._refusal = None

    def _source_tasks(self, initial: Catalogue | None) -> list[asyncio.Task[None]]:
        """Start catalogue refresh, live sweeps, stale reconciling and enrichment.

        Returns
        -------
        list[asyncio.Task[None]]
            Tasks the caller must reap with ``cancel_and_reap``.
        """
        return [
            asyncio.create_task(self._refresh(initial, start_immediately=True)),
            asyncio.create_task(
                run_live_sweeps(
                    self.live_background,
                    self._persist_catalogue_entry,
                    sleep=self._live_sweep_sleep,
                )
            ),
            asyncio.create_task(self.stale_active.run_forever(lambda: self.generation)),
            asyncio.create_task(
                self.activity_enrichment.run_forever(lambda: self.generation)
            ),
        ]

    async def _follow(self, initial: Catalogue | None = None) -> None:
        """Attach one workspace observer and a periodic catalogue refresher.

        The observer's end is always an error: the ``ProtocolError`` from
        ``ObserverErrorRecorder.exit_error``, which is an
        ``UpstreamObserverError`` when Lody reported an error record first.
        """
        owned_tasks: list[asyncio.Task[None]] = []
        try:
            async with observer_lines(
                self.workspace,
                executable=self.executable,
                max_line_bytes=MAX_LINE_BYTES,
            ) as lines:
                position = StreamPosition()
                diagnostics = ObserverErrorRecorder(self.store, self.generation)
                async for line in lines:
                    if await diagnostics.absorb(line, is_following=bool(owned_tasks)):
                        continue
                    event = decode_event(line, self.store.workspace_id, position)
                    await ingest_with_retry(
                        self.store,
                        (event, line),
                        generation=self.generation,
                        sleep=self._sleep,
                    )
                    if event.type == "ready" and not owned_tasks:
                        owned_tasks = self._source_tasks(initial)
                raise diagnostics.exit_error(_OBSERVER_EXITED)
        finally:
            await cancel_and_reap(owned_tasks)

    async def _refresh(
        self, initial: Catalogue | None = None, *, start_immediately: bool = False
    ) -> None:
        """Refresh periodically with bounded storage retries owned by this task."""
        await RefreshLoop(
            self.store,
            self.generation,
            self._refresh_once,
            self._sleep,
        ).run(initial, start_immediately=start_immediately)

    async def _refresh_once(self, catalogue: Catalogue | None = None) -> None:
        """Apply one catalogue read, preserving a live observer on failure."""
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
            await self._refresh_health(self.enrichment_error)
        except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
            await self._refresh_health(
                "Catalogue refresh unavailable; associations may be stale."
            )

    async def _refresh_health(self, error: str | None) -> None:
        """Report a refresh outcome without hiding an observer Lody refused."""
        if self._refusal is None:
            await storage_call(self.store.health("following", self.generation, error))
        else:
            await storage_call(
                self.store.health("disconnected", self.generation, self._refusal)
            )
