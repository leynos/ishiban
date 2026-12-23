"""Bounded GitHub title and stack enrichment for selected inspector sessions.

For example, PullRequestTitles().refresh(urls) updates the process-local memo,
while read(urls) returns cached titles without I/O or memo writes. The reader
owns a process-local read-through memo for titles and default branches; the
durable shared cache is collector-owned.
"""

import asyncio
import collections
import collections.abc as cabc
import dataclasses as dc
import functools
import logging
import time
import typing as typ

import msgspec

from ishiban.cache_entries import fresh_cache_entry, peek_cache_entry
from ishiban.github_app_config import GitHubAppError
from ishiban.github_pr import failure_category, read_pull_requests
from ishiban.github_transport import build_github_app_transport
from ishiban.inspector_defaults import InspectorDefaults
from ishiban.pr_identity import PR_URL, pr_repository
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.default_branch_cache import (
        DefaultBranchCache,
        SharedDefaultBranchFact,
    )
    from ishiban.github_app_http import GitHubResult
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.github_pr import PullRequestLookupResult
    from ishiban.github_translation import GitHubStackFacts

MAX_REQUESTED_PR_URLS = 5
MAX_CACHE_ENTRIES = 256
POSITIVE_TTL_SECONDS = 300.0
NEGATIVE_TTL_SECONDS = 30.0
LOOKUP_TIMEOUT_SECONDS = 20.0
LOGGER = logging.getLogger(__name__)


@dc.dataclass(frozen=True, slots=True)
class _CacheEntry:
    """One bounded positive or negative inspector PR-cache entry."""

    title: str | None
    stack: GitHubStackFacts | None
    expires_at: float


@dc.dataclass(frozen=True, slots=True)
class TitleRefresh:
    """Typed outcome of one explicit inspector memo refresh."""

    titles: dict[str, str]
    is_partial: bool
    failure: str | None = None


@dc.dataclass(frozen=True, slots=True)
class _LookupOutcome:
    """Carry one bounded lookup result or its fixed failure category."""

    lookup: PullRequestLookupResult | None
    failure: str | None = None


class PullRequestLookup(typ.Protocol):
    """Call a bounded pull-request lookup with the shared default-branch cache."""

    def __call__(
        self,
        urls: list[str],
        *,
        default_branches: DefaultBranchCache | None = None,
    ) -> cabc.Coroutine[object, object, PullRequestLookupResult]:
        """Return available PR facts for validated URLs."""
        ...


def _requested_pr_urls(urls: list[str]) -> list[str]:
    """Admit the first five distinct GitHub PR URLs for inspector reads.

    This single policy is shared by title lookup and cached stack projection.
    For example, a duplicate URL does not consume a second lookup slot.

    Returns
    -------
    list[str]
        Valid unique URLs in source order, bounded to the inspector limit.
    """
    return list(dict.fromkeys(url for url in urls if PR_URL.fullmatch(url)))[
        :MAX_REQUESTED_PR_URLS
    ]


class PullRequestTitles:
    """Resolve titles only for valid PR URLs requested by the inspector.

    For example, terminal PR titles remain available without changing stage.
    """

    def __init__(
        self,
        *,
        clock: cabc.Callable[[], float] | None = None,
        lookup: PullRequestLookup | None = None,
        default_branches: DefaultBranchCache | None = None,
        transport_factory: cabc.Callable[[], GitHubAppTransport] | None = None,
    ) -> None:
        """Bind a clock, adapter and default-branch cache to one title cache.

        For example, ``PullRequestTitles(clock=fake_now, lookup=fake_read)``
        keeps expiry and provider responses under test control. Without a
        ``lookup``, the first refresh calls ``transport_factory`` and the
        reader owns the result until ``close()``. Construction performs no
        environment or file access, so an unconfigured server still starts.
        """
        self._cache: collections.OrderedDict[str, _CacheEntry] = (
            collections.OrderedDict()
        )
        self._refresh_lock = asyncio.Lock()
        self._cache_lock = asyncio.Lock()
        self._clock = time.monotonic if clock is None else clock
        self._defaults = InspectorDefaults(clock=self._clock, cache=default_branches)
        self._lookup = lookup
        self._transport_factory = transport_factory or build_github_app_transport
        self._transport: GitHubAppTransport | None = None
        self._lookup_timeout = LOOKUP_TIMEOUT_SECONDS

    async def close(self) -> None:
        """Close any lazily created process-local GitHub App transport."""
        if self._transport is not None:
            transport = self._transport
            self._transport = None
            await transport.close()

    def seed_defaults(self, values: cabc.Mapping[str, SharedDefaultBranchFact]) -> None:
        """Seed shared defaults without overwriting newer local values."""
        for repository, fact in values.items():
            self._defaults.seed(repository, fact)

    def default_branch(self, url: str) -> str | None:
        """Return a fresh memoized default for one PR URL.

        Returns
        -------
        str or None
            The fresh memoized branch, or ``None`` on a miss or expiry.
        """
        repository = pr_repository(url)
        return None if repository is None else self._defaults.get(repository)

    @property
    def default_branch_ttl_seconds(self) -> float:
        """The cache expiry window used for shared defaults."""
        return self._defaults.ttl_seconds

    async def read(self, urls: list[str]) -> dict[str, str]:
        """Return cached nonempty titles without I/O or memo writes.

        This query never performs a lookup, changes recency or prunes an
        entry. Callers run :meth:`refresh` as an explicit command first.

        Parameters
        ----------
        urls : list[str]
            Catalogue PR URLs associated with the selected session.

        Returns
        -------
        dict[str, str]
            Available titles keyed by their original validated URLs.
        """
        requested = _requested_pr_urls(urls)
        if not requested:
            return {}
        async with self._cache_lock:
            titles, _ = self._read_cache(requested, self._clock(), touch=False)
            return titles

    async def refresh(self, urls: list[str]) -> TitleRefresh:
        """Fetch missing titles and update this reader's process-local memos.

        This is the explicit command step: it performs at most one bounded
        lookup for cache misses, records discovered default branches, and
        caches title and stack facts. ``read`` and ``stack_for`` remain pure
        queries.

        Returns
        -------
        TitleRefresh
            Cached titles, whether the lookup was partial, and a fixed
            failure category when no lookup result was available.
        """
        requested = _requested_pr_urls(urls)
        if not requested:
            return TitleRefresh({}, is_partial=False)
        async with self._refresh_lock:
            async with self._cache_lock:
                titles, missing = self._read_cache(requested, self._clock(), touch=True)
            if not missing:
                return TitleRefresh(titles, is_partial=False)
            outcome = await self._lookup_missing(missing)
            async with self._cache_lock:
                missing_titles = self._cache_details(missing, outcome.lookup)
            titles.update(missing_titles)
            batch_failure = (
                outcome.lookup.failure if outcome.lookup is not None else None
            )
            return TitleRefresh(
                titles,
                is_partial=outcome.lookup is None or outcome.lookup.is_partial,
                failure=outcome.failure or batch_failure,
            )

    def record_uses(self, urls: list[str]) -> None:
        """Record process-local uses for the first five valid PR URLs.

        Callers record a request's uses before ``read`` so a default discovered
        by that request's lookup cannot evict a repository the request already
        reused. This is in-memory memo bookkeeping: it advances recency without
        writing the durable shared table or changing an observation TTL.
        """
        seen: set[str] = set()
        for url in _requested_pr_urls(urls):
            repository = pr_repository(url)
            if repository is not None and repository not in seen:
                seen.add(repository)
                self._defaults.record_use(repository)

    async def stack_for(self, urls: list[str]) -> dict[str, object]:
        """Return cached stack facts for requested URLs without another lookup.

        For example, an inaccessible sibling leaves an explicit gap rather
        than inventing a branch relationship.

        Returns
        -------
        dict[str, object]
            Available typed branch and merge facts keyed by requested URL.
        """
        requested = _requested_pr_urls(urls)
        async with self._cache_lock:
            now = self._clock()
            return {
                url: msgspec.to_builtins(entry.stack)
                for url in requested
                if (entry := peek_cache_entry(self._cache, url, now=now)) is not None
                and entry.stack is not None
            }

    def _read_cache(
        self, urls: list[str], now: float, *, touch: bool
    ) -> tuple[dict[str, str], list[str]]:
        """Separate fresh cached titles from URLs that need a lookup.

        ``touch`` selects the refresh command's recency and expiry maintenance;
        the read-only query peeks without changing the cache.

        Returns
        -------
        tuple[dict[str, str], list[str]]
            Titles already known and missing URLs in request order.
        """
        titles: dict[str, str] = {}
        missing: list[str] = []
        for url in urls:
            entry = (
                fresh_cache_entry(self._cache, url, now=now)
                if touch
                else peek_cache_entry(self._cache, url, now=now)
            )
            if entry is None:
                missing.append(url)
                continue
            if entry.title is not None:
                titles[url] = entry.title
        return titles, missing

    async def _lookup_missing(self, urls: list[str]) -> _LookupOutcome:
        """Read titles through the existing bounded adapter or return no facts.

        This command helper applies lookup-observed default branches to this
        reader's process-local read-through memo. It never writes the durable
        shared cache, which is collector-owned.

        Returns
        -------
        _LookupOutcome
            Available adapter facts, or a fixed failure category.
        """
        # Preserve useful titles without exposing provider diagnostics.
        try:
            lookup = await self._run_lookup(urls)
        except (
            TimeoutError,
            msgspec.DecodeError,
            ProtocolError,
            OSError,
            GitHubAppError,
        ) as error:
            category = failure_category(error)
            LOGGER.warning("PR titles unavailable category=%s", category)
            return _LookupOutcome(None, category)
        if lookup.is_partial:
            LOGGER.warning("PR titles incomplete category=partial")
        if isinstance(lookup.default_branches, cabc.Mapping):
            for repository, branch in lookup.default_branches.items():
                self._defaults.remember(repository, branch)
        return _LookupOutcome(lookup)

    async def _run_lookup(self, urls: list[str]) -> PullRequestLookupResult:
        """Invoke an injected lookup or reuse one process-local GitHub App transport.

        Only an injected lookup is wrapped in a timeout. The App transport
        applies the remaining budget per installation group, so it returns
        completed siblings instead of cancelling them at the same tick.

        Returns
        -------
        PullRequestLookupResult
            Available PR facts for ``urls``.
        """
        if self._lookup is not None:
            async with asyncio.timeout(self._lookup_timeout):
                return await self._lookup(urls, default_branches=self._defaults.cache)
        if self._transport is None:
            self._transport = self._transport_factory()
        transport = self._transport
        deadline = self._clock() + self._lookup_timeout

        def read_batch(
            batch_urls: list[str],
            *,
            known_defaults: cabc.Mapping[str, str] | None = None,
        ) -> cabc.Awaitable[tuple[GitHubResult, int]]:
            return transport.read_pr_batch(
                batch_urls,
                known_defaults=known_defaults,
                budget_seconds=deadline - self._clock(),
            )

        return await read_pull_requests(
            urls,
            default_branches=self._defaults.cache,
            transport=read_batch,
        )

    def _cache_details(
        self, urls: list[str], lookup: PullRequestLookupResult | None
    ) -> dict[str, str]:
        """Cache title and stack facts, returning only nonempty titles.

        Returns
        -------
        dict[str, str]
            Known titles from this lookup.
        """
        now = self._clock()
        titles: dict[str, str] = {}
        for url in urls:
            record = lookup.records.get(url) if lookup is not None else None
            title = (
                record.title
                if record is not None and record.title and record.title.strip()
                else None
            )
            ttl = POSITIVE_TTL_SECONDS if title is not None else NEGATIVE_TTL_SECONDS
            stack = (lookup.stack or {}).get(url) if lookup is not None else None
            self._cache[url] = _CacheEntry(
                title=title, stack=stack, expires_at=now + ttl
            )
            self._cache.move_to_end(url)
            if title is not None:
                titles[url] = title
            if len(self._cache) > MAX_CACHE_ENTRIES:
                self._cache.popitem(last=False)
        return titles


def app_pull_request_titles(
    config_directory: pathlib.Path | None,
) -> PullRequestTitles:
    """Bind a title reader to the GitHub App settings in one directory.

    Returns
    -------
    PullRequestTitles
        Reader that owns its App transport until ``close()``.
    """
    factory = functools.partial(build_github_app_transport, config_directory)
    return PullRequestTitles(transport_factory=factory)
