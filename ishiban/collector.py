"""Supervise one read-only workspace observer and reconcile PR metadata.

For example, ``Collector(store, 'leynos').run()`` reconnects after a source
failure without manufacturing successful or failed turns.
"""

import asyncio
import collections.abc as cabc
import contextlib
import dataclasses as dc
import fcntl
import functools
import logging
import secrets
import typing as typ

import msgspec
from sqlalchemy.exc import OperationalError

from ishiban.domain import (
    CatalogueEntry,
    Envelope,
    PullRequest,
    merge_pull_request_facts,
)
from ishiban.github_pr import (
    DefaultBranchCache,
    pr_repository,
    to_domain_stack_facts,
)
from ishiban.lody import PR_URL, child, read_catalogue, read_pull_requests
from ishiban.protocol import Catalogue, ProtocolError, StreamPosition, decode_event
from ishiban.task_ownership import cancel_and_reap
from ishiban.workflow import classify, classify_primary_pr_target

logger = logging.getLogger(__name__)

_ENRICHMENT_WARNING = "GitHub title enrichment unavailable; cached facts may be stale."


def _uses_default_fallback(entries: cabc.Iterable[CatalogueEntry]) -> bool:
    """Report whether any entry classified a base ref without a default branch.

    Returns
    -------
    bool
        ``True`` when at least one primary base ref fell back to ``main``.
    """
    return any(
        entry.primary_pr_base_ref is not None
        and entry.primary_pr_default_branch is None
        for entry in entries
    )


if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.domain import PullRequestStackFacts
    from ishiban.github_pr import _PullRequestLookup
    from ishiban.protocol import RawSession
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class CollectorOptions:
    """Configure one collector's optional collaborators and cache ownership.

    For example, ``CollectorOptions(github=False)`` omits GitHub enrichment,
    while an injected ``default_branches`` cache is shared with the caller.

    Examples
    --------
    >>> CollectorOptions(github=False).github
    False
    """

    executable: str = "lody"
    github: bool = True
    default_branches: DefaultBranchCache | None = None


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
        if self.github:
            await self._enrich_prs(catalogue)
        entries: list[CatalogueEntry] = []
        for session in catalogue.sessions:
            prs = [
                self._pr(record.url, record.status) for record in session.pull_requests
            ]
            entry = self._catalogue_entry(session, prs)
            entries.append(entry)
            await self.store.catalogue(entry, self.generation)
        if _uses_default_fallback(entries):
            logger.warning("PR target default branch unavailable category=fallback")

    def _catalogue_entry(
        self, session: RawSession, prs: list[PullRequest]
    ) -> CatalogueEntry:
        """Build one persisted catalogue entry from explicit PR evidence.

        Returns
        -------
        CatalogueEntry
            The classified entry with primary-PR target provenance.
        """
        decision = classify(prs)
        primary_target = classify_primary_pr_target(prs, self.pr_stack_cache)
        return CatalogueEntry(
            session_id=session.id,
            machine_id=session.machine_id,
            title=session.title,
            archived=session.is_archived,
            repo_full_name=session.repo_full_name,
            branch_name=session.branch_name,
            pull_requests=prs,
            stage=decision.stage,
            stage_reason=decision.reason,
            parent_session_id=session.parent_session_id,
            created_at=session.created_at,
            primary_pr_base_ref=primary_target.base_ref_name,
            primary_pr_default_branch=primary_target.default_branch_name,
            has_non_default_pr_target=primary_target.targets_non_default_branch,
        )

    def _pr(self, url: str, status: str) -> PullRequest:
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
            self.default_branch_cache.get(repo),
        )

    async def _enrich_prs(self, catalogue: Catalogue) -> None:
        """Refresh active PR titles with bounded cached GitHub queries."""
        urls = sorted({
            pr.url
            for session in catalogue.sessions
            for pr in session.pull_requests
            if pr.status in {"draft", "open"} and PR_URL.fullmatch(pr.url)
        })
        try:
            self._remember_lookup(await self._lookup_pull_requests(urls))
        except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
            self.enrichment_error = _ENRICHMENT_WARNING

    async def _lookup_pull_requests(self, urls: list[str]) -> _PullRequestLookup:
        """Read PR facts through the cache-aware adapter.

        Returns
        -------
        _PullRequestLookup
            Cached GitHub PR facts and the partial-result marker.
        """
        return await read_pull_requests(
            urls, default_branches=self.default_branch_cache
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
                self.generation = await self._retry_lifecycle_write(
                    "generation", self.store.begin_generation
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
            await self._retry_lifecycle_write(
                "disconnected health",
                functools.partial(
                    self.store.health, "disconnected", self.generation, summary
                ),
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

    @staticmethod
    async def _retry_lifecycle_write(
        operation: typ.Literal["generation", "disconnected health"],
        write: cabc.Callable[[], cabc.Awaitable[int]],
    ) -> int:
        """Retry collector generation or disconnect writes before advancing.

        For example, a generation whose commit lost its acknowledgement is not
        used by an observer; only a later returned generation is confirmed.

        Returns
        -------
        int
            The acknowledged generation or health cursor.
        """
        retry_delay = 1.0
        while True:
            try:
                return await write()
            except OperationalError:
                logger.warning(
                    "Collector %s storage unavailable; retrying in %s seconds.",
                    operation,
                    retry_delay,
                )
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)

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


@contextlib.contextmanager
def collector_lock(directory: pathlib.Path) -> cabc.Iterator[None]:
    """Exclude a second collector; for example, lock the shared state directory.

    Yields
    ------
    None
        Exclusive ownership of the collector state directory.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "collector.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
