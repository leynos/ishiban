"""Bounded read-only GitHub GraphQL pull-request metadata lookup.

For example, ``read_pull_requests(urls, transport=client.read_pr_batch)``
queries at most forty validated GitHub PR selections per request, preserving
successful facts when a batch returns partial data or fails. Transport,
translation and default-branch resolution live in their own units; this module
owns orchestration and the bounded diagnostic policy.
"""

import asyncio
import collections.abc as cabc
import dataclasses as dc
import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.default_branch_cache import DefaultBranchCache, resolve_default_branch
from ishiban.domain import PullRequest
from ishiban.github_app_config import GitHubAppAuthError, GitHubAppError
from ishiban.github_app_diagnostics import failure_category
from ishiban.github_translation import (
    GitHubStackFacts,
    to_domain_stack_facts,
    translate_results,
)
from ishiban.github_transport import GitHubResult
from ishiban.pr_identity import PR_URL
from ishiban.protocol import ProtocolError
from ishiban.task_ownership import run_bounded_workers

type GitHubTransport = cabc.Callable[..., cabc.Awaitable[tuple[GitHubResult, int]]]

__all__ = [
    "PullRequestLookupResult",
    "failure_category",
    "read_pull_requests",
    "to_domain_stack_facts",
    "unconfigured_transport",
]

LOGGER = diagnostics.get_logger(__name__)
# GitHub advises few concurrent requests. Four read 1,000 pull requests in about
# a third of the time, and leave most of its limit of 100 to other clients.
BATCH_CONCURRENCY = 4
# Leave part of the collector's 120-second refresh for its other work.
LOOKUP_SECONDS = 80.0
_LOGGED_FAILURES = frozenset({
    "rate_limited",
    "auth",
    "not_installed",
    "http",
    "deadline",
    "protocol",
    "cli",
})


class PullRequestLookupResult(msgspec.Struct):
    """Carry available PR facts and an explicit partial-result marker."""

    records: dict[str, PullRequest]
    is_partial: bool
    stack: dict[str, GitHubStackFacts] | None = None
    default_branches: dict[str, str] | None = None
    failure: str | None = None


@dc.dataclass(frozen=True, slots=True)
class _LookupContext:
    """Carry one batch's cache, query and transport inputs."""

    transport: GitHubTransport
    default_branches: DefaultBranchCache | None = None
    query_defaults: dict[str, str] | None = None
    known_defaults: dict[str, str] | None = None


def unconfigured_transport(*_args: object, **_options: object) -> typ.NoReturn:
    """Stand in for a GitHub client, or its factory, when a caller supplies none.

    A lookup through it reports ``auth`` without reading any settings.

    Raises
    ------
    GitHubAppAuthError
        Always, because no GitHub App client was supplied.
    """
    message = "GitHub App is not configured."
    raise GitHubAppAuthError(message)


@dc.dataclass(slots=True)
class _Lookup:
    """Hold what the batches of one lookup have found so far."""

    transport: GitHubTransport
    default_branches: DefaultBranchCache | None
    known_defaults: dict[str, str]
    finished: dict[int, PullRequestLookupResult] = dc.field(default_factory=dict)
    is_refused: bool = False

    async def read(self, item: tuple[int, list[str]]) -> None:
        """Read one batch, unless GitHub has refused an earlier request."""
        if self.is_refused:
            return
        index, batch = item
        # A batch that runs beside this one cannot change what it asked for.
        known = dict(self.known_defaults)
        try:
            lookup = await _read_pr_batch(
                batch,
                _LookupContext(
                    default_branches=self.default_branches,
                    query_defaults=known,
                    known_defaults=known,
                    transport=self.transport,
                ),
            )
        except (
            OSError,
            TimeoutError,
            ProtocolError,
            msgspec.DecodeError,
            GitHubAppError,
        ) as error:
            lookup = PullRequestLookupResult(
                records={}, is_partial=True, failure=failure_category(error)
            )
        self.finished[index] = lookup
        self.is_refused |= lookup.failure == "rate_limited"
        for repository, name in (lookup.default_branches or {}).items():
            self.known_defaults.setdefault(repository, name)

    def merge(self, count: int) -> tuple[PullRequestLookupResult, set[str]]:
        """Combine ``count`` batches in input order, whichever finished first.

        Returns
        -------
        tuple
            The combined result, and each failure category for the log.
        """
        finished = [self.finished[index] for index in sorted(self.finished)]
        has_gap = len(finished) < count
        failures = self._failures(finished, has_gap=has_gap)
        records = _combined(lookup.records for lookup in finished)
        # A batch may omit a default branch that one beside it has found.
        _apply_cached_defaults(
            records,
            self.known_defaults,
            _LookupContext(self.transport, known_defaults=self.known_defaults),
        )
        result = PullRequestLookupResult(
            records=records,
            is_partial=has_gap or any(lookup.is_partial for lookup in finished),
            stack=_combined(lookup.stack for lookup in finished),
            # Keep the first name found, as the later queries would have.
            default_branches=_combined(
                lookup.default_branches for lookup in reversed(finished)
            ),
            failure=next(iter(failures), None),
        )
        return result, set(failures)

    def _failures(
        self, finished: list[PullRequestLookupResult], *, has_gap: bool
    ) -> list[str]:
        """List the logged failure categories, with the one to report first.

        Returns
        -------
        list of str
            For example, ``["rate_limited", "http"]``, in which a refusal
            comes before an earlier batch's failure.
        """
        found = [lookup.failure for lookup in finished if lookup.failure]
        logged = [category for category in found if category in _LOGGED_FAILURES]
        if self.is_refused:
            return ["rate_limited", *logged]
        # Only a refusal or the deadline leaves a batch unfinished.
        return [*logged, "deadline"] if has_gap else logged


def _combined[Value](
    parts: cabc.Iterable[dict[str, Value] | None],
) -> dict[str, Value]:
    """Join the facts of several batches, where a later one wins.

    Returns
    -------
    dict
        For example, ``{"a": 1}``, ``None`` and ``{"b": 2}`` give both keys.
    """
    return {key: value for part in parts if part for key, value in part.items()}


async def read_pull_requests(
    urls: list[str],
    *,
    transport: GitHubTransport,
    default_branches: DefaultBranchCache | None = None,
    limit_seconds: float = LOOKUP_SECONDS,
) -> PullRequestLookupResult:
    """Read associated PR facts in batches of at most forty GraphQL fields.

    The first batch runs alone. It finds most default branches, and a GitHub
    that refuses requests is asked only once. The others then run at most
    ``BATCH_CONCURRENCY`` at a time. For example, inaccessible PRs are omitted
    so callers preserve an explicit unknown classification rather than
    inventing a title or draft status.

    A partial result retains facts from successful fields and batches. After a
    rate limit no further batch starts, but those already running may finish.
    When ``limit_seconds`` expires, unfinished batches are cancelled. When
    ``default_branches`` is supplied, cached repositories omit
    ``defaultBranchRef`` from subsequent queries until their entry expires.

    Returns
    -------
    PullRequestLookupResult
        Available facts and whether any requested fact could not be refreshed.

    Raises
    ------
    TimeoutError
        If a deadline of the caller, rather than this one, expires.
    """
    batches = list(enumerate(_valid_batches(urls)))
    lookup = _Lookup(transport, default_branches, _cache_snapshot(default_branches))
    try:
        async with asyncio.timeout(limit_seconds) as deadline:
            for group in (batches[:1], batches[1:]):
                await run_bounded_workers(
                    group, lookup.read, concurrency=BATCH_CONCURRENCY
                )
    except TimeoutError:
        if not deadline.expired():
            raise
    result, failures = lookup.merge(len(batches))
    _log_lookup_outcome(failures, is_partial=result.is_partial)
    return result


def _cache_snapshot(default_branches: DefaultBranchCache | None) -> dict[str, str]:
    """Return repository defaults known when the lookup starts.

    The snapshot omits ``defaultBranchRef`` from the query and remains
    authoritative for this lookup's resolution. An entry that expires after
    the query is built is not re-queried mid-lookup; the snapshot value
    classifies this batch without extending the cache's observation TTL.

    Returns
    -------
    dict[str, str]
        Branch names keyed by repository; empty without a cache.
    """
    if default_branches is None:
        return {}
    return {
        repository: fact.branch_name
        for repository, fact in default_branches.facts().items()
    }


def _valid_batches(urls: list[str]) -> cabc.Iterator[list[str]]:
    """Yield bounded batches containing only validated GitHub PR URLs.

    Yields
    ------
    list of str
        Validated URL batches of at most forty entries.
    """
    for start in range(0, len(urls), 40):
        batch = [url for url in urls[start : start + 40] if PR_URL.fullmatch(url)]
        if batch:
            yield batch


def _log_lookup_outcome(failure_categories: set[str], *, is_partial: bool) -> None:
    """Emit one bounded warning per failed category or a partial marker."""
    for category in sorted(failure_categories):
        LOGGER.warning(f"GitHub PR lookup unavailable category={category}")
    if is_partial and not failure_categories:
        LOGGER.warning("GitHub PR lookup incomplete category=partial")


async def _read_pr_batch(
    urls: list[str], context: _LookupContext
) -> PullRequestLookupResult:
    """Query and translate one bounded batch of validated GitHub PR URLs.

    Returns
    -------
    PullRequestLookupResult
        Available facts and any missing data in this bounded batch.
    """
    result, returncode = await context.transport(
        urls, known_defaults=context.query_defaults
    )
    batch = translate_results(
        urls,
        result,
        known_defaults=context.known_defaults,
    )
    _apply_cached_defaults(batch.records, batch.default_branches, context)
    return PullRequestLookupResult(
        records=batch.records,
        is_partial=batch.is_partial or returncode != 0 or bool(result.errors),
        stack=batch.stack,
        default_branches=batch.default_branches,
        failure=result.partial_failure,
    )


def _apply_cached_defaults(
    records: dict[str, PullRequest],
    batch_defaults: dict[str, str],
    context: _LookupContext,
) -> None:
    """Fill response-omitted defaults from live or same-lookup cache facts."""
    for url, record in records.items():
        if record.default_branch_name is not None:
            continue
        default = resolve_default_branch(
            url,
            batch_defaults,
            context.default_branches,
            known_defaults=context.known_defaults,
        )
        if default is not None:
            records[url] = msgspec.structs.replace(record, default_branch_name=default)
