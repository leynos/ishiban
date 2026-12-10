"""Supervise one read-only workspace observer and reconcile PR metadata.

The collector owns the refresh cycle end to end: observer, bounded retries,
health, reconciliation and enrichment caches share one generation and one
transaction. Catalogue construction and default persistence live elsewhere.

For example, ``Collector(store, 'leynos').run()`` reconnects after a source
failure without manufacturing successful or failed turns.
"""

import asyncio
import collections.abc as cabc
import functools
import logging
import secrets
import typing as typ

import msgspec
from sqlalchemy.exc import OperationalError

from ishiban.collector_catalogue import CatalogueBuilder
from ishiban.collector_defaults import (
    persist_shared_defaults,
    record_default_uses,
    resolved_defaults,
    seed_shared_defaults,
)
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
from ishiban.github_translation import to_domain_stack_facts
from ishiban.lody import child, read_catalogue
from ishiban.pr_identity import PR_URL, pr_repository
from ishiban.protocol import Catalogue, ProtocolError, StreamPosition, decode_event
from ishiban.task_ownership import cancel_and_reap

logger = logging.getLogger(__name__)

_ENRICHMENT_WARNING = "GitHub title enrichment unavailable; cached facts may be stale."


if typ.TYPE_CHECKING:
    from ishiban.domain import PullRequestStackFacts
    from ishiban.github_pr import GitHubTransport, _PullRequestLookup
    from ishiban.protocol import RawPR
    from ishiban.storage import Store


class Collector:
    """Own the observer child and bounded catalogue refresh task.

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
        self.pr_cache: dict[str, PullRequest] = {}
        self.pr_stack_cache: dict[str, PullRequestStackFacts] = {}
        self.default_branch_cache = (
            DefaultBranchCache()
            if selected.default_branches is None
            else selected.default_branches
        )
        self.github_transport: GitHubTransport | None = selected.github_transport
        self.generation = 0
        self.enrichment_error: str | None = None

    async def reconcile(self, catalogue: Catalogue) -> None:
        """Merge explicit associations without deleting omitted sessions.

        For example, a failed title lookup preserves previous known PR titles.

        Raises
        ------
        ProtocolError
            If the catalogue is from a different workspace.
        """
        if catalogue.workspace_id != self.store.workspace_id:
            message = "Catalogue belongs to a different workspace."
            raise ProtocolError(message)
        await seed_shared_defaults(self.store, self.default_branch_cache, logger=logger)
        record_default_uses(
            self.default_branch_cache,
            (
                record.url
                for session in catalogue.sessions
                for record in session.pull_requests
            ),
        )
        if self.github:
            await self._enrich_prs(catalogue)
            await persist_shared_defaults(
                self.store, self.default_branch_cache, logger=logger
            )
        previous = await self._previous_primary_urls(catalogue)
        entries: list[CatalogueEntry] = []
        for session in catalogue.sessions:
            urls = [record.url for record in session.pull_requests]
            defaults = resolved_defaults(self.default_branch_cache, urls)
            prs = [
                self._pr(record.url, record.status, defaults.get(record.url))
                for record in session.pull_requests
            ]
            entry = CatalogueBuilder(
                stack_facts=self.pr_stack_cache,
                default_branch_cache=self.default_branch_cache,
                previous_primary_url=previous.get(session.id),
            ).build(session, prs)
            entries.append(entry)
            await self.store.catalogue(entry, self.generation)
        if uses_default_branch_fallback(entries):
            logger.warning("PR target default branch unavailable category=fallback")

    async def _previous_primary_urls(self, catalogue: Catalogue) -> dict[str, str]:
        """Return persisted primaries for sessions lacking stack evidence.

        One session's successful enrichment must not discard another's primary.

        Returns
        -------
        dict of str to str
            Persisted primary PR URL by session identity.
        """
        primary_urls: dict[str, str] = {}
        for session in catalogue.sessions:
            urls = {record.url for record in session.pull_requests}
            if urls & self.pr_stack_cache.keys():
                continue
            projection = await self.store.session_projection(session.id)
            primary = None if projection is None else projection.get("primaryPrUrl")
            if isinstance(primary, str):
                primary_urls[session.id] = primary
        return primary_urls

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

    def _needs_enrichment(self, pr: RawPR) -> bool:
        """Report whether one PR needs refreshed GitHub facts.

        Returns
        -------
        bool
            ``True`` for active or uncached PRs, and for cached terminal PRs
            whose repository default has expired.
        """
        if pr.status in {"draft", "open"} or pr.url not in self.pr_cache:
            return True
        repository = pr_repository(pr.url)
        return (
            repository is not None and self.default_branch_cache.get(repository) is None
        )

    async def _enrich_prs(self, catalogue: Catalogue) -> None:
        """Refresh active and stale PR facts with bounded GitHub queries."""
        urls = sorted({
            pr.url
            for session in catalogue.sessions
            for pr in session.pull_requests
            if PR_URL.fullmatch(pr.url) and self._needs_enrichment(pr)
        })
        self._remember_lookup(await self._lookup_pull_requests(urls))

    async def _lookup_pull_requests(self, urls: list[str]) -> _PullRequestLookup:
        """Read PR facts through the cache-aware adapter.

        Returns
        -------
        _PullRequestLookup
            Cached GitHub PR facts and the partial-result marker.
        """
        return await read_pull_requests(
            urls,
            default_branches=self.default_branch_cache,
            transport=self.github_transport,
        )

    def _remember_lookup(self, lookup: _PullRequestLookup) -> None:
        """Retain successful facts and apply discovered default branches."""
        self.pr_cache.update(lookup.records)
        if isinstance(lookup.stack, cabc.Mapping):
            self.pr_stack_cache.update({
                url: to_domain_stack_facts(url, facts)
                for url, facts in lookup.stack.items()
            })
        if isinstance(lookup.default_branches, cabc.Mapping):
            for repository, branch in lookup.default_branches.items():
                self.default_branch_cache.remember(repository, branch)
        self.enrichment_error = _ENRICHMENT_WARNING if lookup.is_partial else None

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
                    "generation", self.store.begin_generation, asyncio.sleep
                )
                has_confirmed_generation = True
                catalogue = initial
                initial = None
                await self._observe_generation(catalogue)
                await asyncio.sleep(delay + secrets.randbelow(1000) / 1000)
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
                asyncio.sleep,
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
        command = (
            self.executable,
            "session",
            "observe",
            "--workspace",
            self.workspace,
            "--all",
            "--jsonl",
            "--follow",
        )
        refresh: asyncio.Task[None] | None = None
        try:
            async with child(command) as process:
                if process.stdout is None:
                    message = "Observer stdout unavailable."
                    raise ProtocolError(message)
                position = StreamPosition()
                while line := await process.stdout.readline():
                    event = decode_event(line, self.store.workspace_id, position)
                    await self._ingest_with_retry(event, line)
                    if event.type == "ready" and refresh is None:
                        refresh = asyncio.create_task(
                            self._refresh(initial, start_immediately=True)
                        )
                message = (
                    "Observer exited; historical gaps cannot be replayed upstream."
                )
                raise ProtocolError(message)
        finally:
            if refresh is not None:
                await cancel_and_reap((refresh,))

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
                await asyncio.sleep(retry_delay)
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
            await asyncio.sleep(300)
        while True:
            try:
                await self._refresh_once(initial)
            except OperationalError:
                await self._report_refresh_failure(
                    is_initial=is_initial, retry_delay=retry_delay
                )
                retry_delay = min(retry_delay * 2, 30)
            else:
                initial = None
                is_initial = False
                retry_delay = 1.0
                await asyncio.sleep(300)

    async def _report_refresh_failure(
        self, *, is_initial: bool, retry_delay: float
    ) -> None:
        """Publish catalogue storage trouble before the next bounded retry."""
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
        await asyncio.sleep(retry_delay)

    async def _refresh_once(self, catalogue: Catalogue | None = None) -> None:
        """Apply one catalogue read, preserving a live observer on failure."""
        try:
            current = catalogue or await read_catalogue(self.workspace, self.executable)
            await self.reconcile(current)
            await self.store.health("following", self.generation, self.enrichment_error)
        except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
            await self.store.health(
                "following",
                self.generation,
                "Catalogue refresh unavailable; associations may be stale.",
            )
