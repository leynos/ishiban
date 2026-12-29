"""Bounded read-only GitHub GraphQL pull-request metadata lookup.

For example, ``read_pull_requests(urls, transport=client.read_pr_batch)``
queries at most forty validated GitHub PR selections per request, preserving
successful facts when a batch returns partial data or fails. Transport,
translation and default-branch resolution live in their own units; this module
owns orchestration and the bounded diagnostic policy.
"""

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

type GitHubTransport = cabc.Callable[..., cabc.Awaitable[tuple[GitHubResult, int]]]

__all__ = [
    "PullRequestLookupResult",
    "failure_category",
    "read_pull_requests",
    "to_domain_stack_facts",
    "unconfigured_transport",
]

LOGGER = diagnostics.get_logger(__name__)
_RECOVERABLE_FAILURES = frozenset({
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


async def read_pull_requests(
    urls: list[str],
    *,
    transport: GitHubTransport,
    default_branches: DefaultBranchCache | None = None,
) -> PullRequestLookupResult:
    """Read associated PR facts in batches of at most forty GraphQL fields.

    For example, inaccessible PRs are omitted so callers preserve an explicit
    unknown classification rather than inventing a title or draft status. A
    partial result retains facts from successful fields and batches. A rate
    limit stops this lookup after the current batch. When
    ``default_branches`` is supplied, cached repositories omit
    ``defaultBranchRef`` from subsequent queries until their entry expires.

    Returns
    -------
    PullRequestLookupResult
        Available facts and whether any requested fact could not be refreshed.
    """
    results: dict[str, PullRequest] = {}
    stack: dict[str, GitHubStackFacts] = {}
    snapshot = _cache_snapshot(default_branches)
    discovered_defaults: dict[str, str] = {}
    failure_categories: set[str] = set()
    failure: str | None = None
    is_partial = False
    for batch in _valid_batches(urls):
        try:
            context = _LookupContext(
                default_branches=default_branches,
                query_defaults={**snapshot, **discovered_defaults},
                known_defaults={**snapshot, **discovered_defaults},
                transport=transport,
            )
            lookup = await _read_pr_batch(batch, context)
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
        results.update(lookup.records)
        stack.update(lookup.stack or {})
        discovered_defaults.update(lookup.default_branches or {})
        is_partial |= lookup.is_partial
        if lookup.failure == "rate_limited":
            # Preserve aliases from the refused response before stopping.
            failure_categories.add(lookup.failure)
            failure = lookup.failure
            is_partial = True
            break
        if lookup.failure in _RECOVERABLE_FAILURES:
            failure_categories.add(lookup.failure)
            failure = failure or lookup.failure
    _log_lookup_outcome(failure_categories, is_partial=is_partial)
    return PullRequestLookupResult(
        records=results,
        is_partial=is_partial,
        stack=stack,
        default_branches=discovered_defaults,
        failure=failure,
    )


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
