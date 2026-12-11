"""Supervise one read-only workspace observer and reconcile PR metadata.

The collector owns the refresh cycle end to end: observer, bounded retries,
health, reconciliation and enrichment caches share one generation and one
transaction. Catalogue construction and default persistence live elsewhere.

For example, ``Collector(store, 'leynos').run()`` reconnects after a source
failure without manufacturing successful or failed turns.
"""

import asyncio
import functools
import logging
import secrets
import typing as typ

import msgspec
from sqlalchemy.exc import OperationalError

from ishiban.activity_enrichment import CollectorEnricher, make_lody_semaphore
from ishiban.background_tasks import BackgroundTaskTracker, read_background_tasks
from ishiban.collector_catalogue import CatalogueBuilder, resolve_catalogue_entry
from ishiban.collector_defaults import (
    SharedDefaultsStatus,
    SharedDefaultsSync,
    resolved_defaults,
)
from ishiban.collector_enrichment import EnrichmentCaches, read_catalogue_facts
from ishiban.collector_retry import retry_lifecycle_write
from ishiban.collector_wiring import CollectorOptions
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import (
    CatalogueEntry,
    Envelope,
    PullRequest,
    merge_pull_request_facts,
    uses_default_branch_fallback,
)
from ishiban.github_pr import read_pull_requests
from ishiban.live_background_probe import LiveBackgroundSweeper
from ishiban.lody import child, read_catalogue
from ishiban.pr_identity import PR_URL, pr_repository
from ishiban.protocol import Catalogue, ProtocolError, StreamPosition, decode_event
from ishiban.stale_active_reconciler import StaleActiveReconciler
from ishiban.task_ownership import cancel_and_reap
from ishiban.task_ownership import collector_lock as collector_lock

logger = logging.getLogger(__name__)
OBSERVE_FLAGS = ("session", "observe", "--workspace")
OBSERVE_TAIL = ("--all", "--jsonl", "--follow")

async def _default_sleep(delay: float) -> None:
    """Sleep for ``delay`` seconds through the current asyncio implementation."""
    await asyncio.sleep(delay)


if typ.TYPE_CHECKING:
    from ishiban.background_tasks import BackgroundTaskLookup
    from ishiban.domain import PullRequestStackFacts
    from ishiban.github_pr import GitHubTransport, PullRequestLookupResult
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.protocol import RawSession
    from ishiban.storage import Store


class Collector:
    """Own the observer child and bounded catalogue/reconciliation tasks.

    Examples
    --------
    ``Collector(store, "leynos", options=CollectorOptions(github=False))``
    omits optional GitHub reads.
    """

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
        self.enrichment = EnrichmentCaches()
        self.lody_semaphore = make_lody_semaphore()
        self.background_tasks = BackgroundTaskTracker()
        self.live_background = LiveBackgroundSweeper(
            workspace, self.executable, self.background_tasks
        )
        self.live_background.semaphore = self.lody_semaphore
        self.stale_active = StaleActiveReconciler(store, workspace, self.executable)
        self.stale_active.reader.semaphore = self.lody_semaphore
        self.activity_enrichment = CollectorEnricher(store, workspace, self.executable)
        self.activity_enrichment.semaphore = self.lody_semaphore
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

        For example, a failed title lookup preserves previous known PR titles.
        Catalogue writes may raise ``OperationalError`` when storage is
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
        facts = await read_catalogue_facts(self.store, catalogue)
        entries: dict[str, CatalogueEntry] = {}
        for session in catalogue.sessions:
            resolved = self._resolved_entry(session, facts.get(session.id))
            entries[session.id] = resolved
            await self.store.catalogue(resolved, self.generation)
        self.enrichment.retain(urls)
        if uses_default_branch_fallback(entries.values()):
            logger.warning("PR target default branch unavailable category=fallback")
        self.live_background.note_catalogue(catalogue.sessions, entries)
        self.stale_active.note_catalogue(catalogue.sessions)
        self.activity_enrichment.note_catalogue(catalogue.sessions)

    async def _persist_catalogue_entry(self, entry: CatalogueEntry) -> None:
        """Persist one updated catalogue entry for the current generation."""
        await self.store.catalogue(entry, self.generation)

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
        urls = [record.url for record in session.pull_requests]
        defaults = resolved_defaults(self.default_branch_cache, urls)
        prs = [
            self._pr(record.url, record.status, defaults.get(record.url))
            for record in session.pull_requests
        ]
        previous_primary_url = (
            persisted.target.url
            if persisted is not None and persisted.target is not None
            else None
        )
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

    def _pr(self, url: str, status: str, repository_default: str | None) -> PullRequest:
        """Use safe validated links; for example, a foreign URL stays unknown.

        Returns
        -------
        PullRequest
            Known cached PR facts or an explicitly unknown association.
        """
        repo = pr_repository(url)
        if repo is None:
            return PullRequest(url="", status="unknown")
        return merge_pull_request_facts(
            url,
            status,
            self.pr_cache.get(url),
            repository_default,
        )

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
        """Observe continuously until cancellation, with bounded restart backoff.

        A disconnect retains last-known running state and makes source loss
        visible through a separately persisted collector event.
        """
        delay = 1.0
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
                await self._observe_generation(catalogue)
                await self._sleep(delay + secrets.randbelow(1000) / 1000)
                delay = min(delay * 2, 30)
        finally:
            await self._stop_if_confirmed(
                has_confirmed_generation=has_confirmed_generation
            )

    async def _observe_generation(self, catalogue: Catalogue | None) -> None:
        """Follow one acknowledged generation and persist source loss.

        For example, an observer exit records disconnected health before the
        next generation starts.
        """
        try:
            await self._follow(catalogue)
        except (OSError, TimeoutError, ValueError, msgspec.DecodeError) as error:
            summary = f"Lody source failure ({type(error).__name__}); reconnecting."
            if isinstance(error, ProtocolError):
                summary = str(error)
            await retry_lifecycle_write(
                "disconnected health",
                functools.partial(
                    self.store.health, "disconnected", self.generation, summary
                ),
                self._sleep,
            )

    async def _stop_if_confirmed(self, *, has_confirmed_generation: bool) -> None:
        """Avoid a stale stopped write after an unacknowledged generation.

        For example, cancellation after a lost generation acknowledgement
        leaves the committed connecting state visible as a partial outcome.
        """
        if not has_confirmed_generation:
            logger.warning("Collector stopped health skipped; generation unconfirmed.")
            return
        try:
            await self.store.health("stopped", self.generation)
        except OperationalError:
            logger.warning("Collector stopped health could not be persisted.")

    async def _follow(self, initial: Catalogue | None = None) -> None:
        """Attach one workspace observer and a periodic catalogue refresher.

        Raises
        ------
        ProtocolError
            If stdout is unavailable or the observer exits.
        """
        command = (self.executable, *OBSERVE_FLAGS, self.workspace, *OBSERVE_TAIL)
        owned_tasks: list[asyncio.Task[None]] = []
        try:
            async with child(command) as process:
                if process.stdout is None:
                    message = "Observer stdout unavailable."
                    raise ProtocolError(message)
                position = StreamPosition()
                while line := await process.stdout.readline():
                    event = decode_event(line, self.store.workspace_id, position)
                    await self._ingest_with_retry(event, line)
                    if event.type == "ready" and not owned_tasks:
                        owned_tasks = [
                            asyncio.create_task(
                                self._refresh(initial, start_immediately=True)
                            ),
                            asyncio.create_task(
                                self.live_background.run_forever(
                                    self._persist_catalogue_entry
                                )
                            ),
                            asyncio.create_task(
                                self.stale_active.run_forever(lambda: self.generation)
                            ),
                            asyncio.create_task(
                                self.activity_enrichment.run_forever(
                                    lambda: self.generation
                                )
                            ),
                        ]
                message = (
                    "Observer exited; historical gaps cannot be replayed upstream."
                )
                raise ProtocolError(message)
        finally:
            await cancel_and_reap(owned_tasks)

    async def _ingest_with_retry(self, event: Envelope, line: bytes) -> None:
        """Retain one decoded observer record until its commit is acknowledged.

        For example, a lost acknowledgement repeats the same stream identity
        and sequence; journal deduplication preserves one committed event.
        """
        retry_delay = 1.0
        while True:
            try:
                await self.store.ingest(event, self.generation, raw=line)
            except OperationalError:
                logger.warning(
                    "Observer storage unavailable; retrying in %s seconds.",
                    retry_delay,
                )
                await self._sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
            else:
                return

    async def _refresh(
        self, initial: Catalogue | None = None, *, start_immediately: bool = False
    ) -> None:
        """Retry storage failures with capped backoff while observation continues."""
        is_initial = start_immediately
        retry_delay = 1.0
        if not start_immediately:
            await self._sleep(300)
        while True:
            try:
                await self._refresh_once(initial)
            except OperationalError:
                await self._publish_refresh_failure(
                    is_initial=is_initial, retry_delay=retry_delay
                )
                await self._sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
            else:
                initial = None
                is_initial = False
                retry_delay = 1.0
                await self._sleep(300)

    async def _publish_refresh_failure(
        self, *, is_initial: bool, retry_delay: float
    ) -> None:
        """Publish catalogue storage trouble before the next bounded retry.

        Pacing belongs to ``_refresh``, which owns the injected sleep.
        """
        logger.warning(
            "Catalogue storage unavailable; retrying in %s seconds.", retry_delay
        )
        state = "catalogue_ready" if is_initial else "following"
        try:
            await self.store.health(
                state,
                self.generation,
                "Catalogue storage unavailable; retrying.",
            )
        except OperationalError:
            logger.warning("Catalogue storage warning could not be persisted.")

    async def _refresh_once(self, catalogue: Catalogue | None = None) -> None:
        """Apply one catalogue read, preserving a live observer on failure."""
        try:
            if not self.background_tasks.is_hydrated:
                self.background_tasks.hydrate_from_snapshot(await self.store.snapshot())
            current = catalogue or await read_catalogue(self.workspace, self.executable)
            background_tasks = None
            if current.sessions:
                background_tasks = await read_background_tasks(
                    self.workspace, self.executable
                )
            await self.reconcile(current, background_tasks=background_tasks)
            await self.store.health("following", self.generation, self.enrichment_error)
        except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
            await self.store.health(
                "following",
                self.generation,
                "Catalogue refresh unavailable; associations may be stale.",
            )
