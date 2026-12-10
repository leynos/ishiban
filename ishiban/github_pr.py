"""Bounded read-only GitHub GraphQL pull-request metadata lookup.

For example, ``read_pull_requests(urls)`` queries at most forty validated
GitHub PR selections per request, preserving successful facts when a batch
returns partial data or fails. Transport, translation and default-branch
resolution live in their own units; this module owns orchestration and the
bounded diagnostic policy.
"""

import logging
import typing as typ

import msgspec

# msgspec resolves Struct field types at class creation, so this is not type-only.
from ishiban.domain import PullRequest  # ruff: ignore[typing-only-first-party-import]
from ishiban.github_translation import (
    GitHubStackFacts,
    to_domain_stack_facts,
    translate_results,
)
from ishiban.github_transport import read_github_result
from ishiban.pr_identity import PR_URL
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.default_branch_cache import DefaultBranchCache

__all__ = [
    "_PullRequestLookup",
    "read_pull_requests",
    "to_domain_stack_facts",
]

LOGGER = logging.getLogger(__name__)


class _PullRequestLookup(msgspec.Struct):
    """Carry available PR facts and an explicit partial-result marker."""

    records: dict[str, PullRequest]
    is_partial: bool
    stack: dict[str, GitHubStackFacts] | None = None
    default_branches: dict[str, str] | None = None


def _failure_category(error: BaseException) -> str:
    """Map one lookup failure to its bounded diagnostic category.

    Returns
    -------
    str
        ``deadline``, ``protocol`` or ``cli`` for the documented contract.
    """
    match error:
        case TimeoutError():
            return "deadline"
        case ProtocolError() | msgspec.DecodeError():
            return "protocol"
        case _:
            return "cli"


async def read_pull_requests(
    urls: list[str],
    *,
    default_branches: DefaultBranchCache | None = None,
) -> _PullRequestLookup:
    """Read associated PR facts in batches of at most forty GraphQL fields.

    For example, inaccessible PRs are omitted so callers preserve an explicit
    unknown classification rather than inventing a title or draft status. A
    partial result retains facts from successful fields and batches. When
    ``default_branches`` is supplied, cached repositories omit
    ``defaultBranchRef`` from subsequent queries until their entry expires.

    Returns
    -------
    _PullRequestLookup
        Available facts and whether any requested fact could not be refreshed.
    """
    results: dict[str, PullRequest] = {}
    stack: dict[str, GitHubStackFacts] = {}
    snapshot = _cache_snapshot(default_branches)
    discovered_defaults: dict[str, str] = {}
    failure_categories: set[str] = set()
    is_partial = False
    for batch in _valid_batches(urls):
        try:
            lookup = await _read_pr_batch(
                batch,
                default_branches=default_branches,
                query_defaults={**snapshot, **discovered_defaults},
                known_defaults=discovered_defaults,
            )
        except (OSError, TimeoutError, ProtocolError, msgspec.DecodeError) as error:
            failure_categories.add(_failure_category(error))
            is_partial = True
            continue
        results.update(lookup.records)
        stack.update(lookup.stack or {})
        discovered_defaults.update(lookup.default_branches or {})
        is_partial |= lookup.is_partial
    _log_lookup_outcome(failure_categories, is_partial=is_partial)
    return _PullRequestLookup(
        records=results,
        is_partial=is_partial,
        stack=stack,
        default_branches=discovered_defaults,
    )


def _cache_snapshot(default_branches: DefaultBranchCache | None) -> dict[str, str]:
    """Return repository defaults known when the lookup starts.

    The snapshot only omits ``defaultBranchRef`` from the query; resolution
    always consults the live cache, so an entry that expires in flight cannot
    be returned.

    Returns
    -------
    dict[str, str]
        Branch names keyed by repository; empty without a cache.
    """
    if default_branches is None:
        return {}
    return {
        repository: fact[0] for repository, fact in default_branches.facts().items()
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
        LOGGER.warning("GitHub PR lookup unavailable category=%s", category)
    if is_partial and not failure_categories:
        LOGGER.warning("GitHub PR lookup incomplete category=partial")


async def _read_pr_batch(
    urls: list[str],
    *,
    default_branches: DefaultBranchCache | None = None,
    query_defaults: dict[str, str] | None = None,
    known_defaults: dict[str, str] | None = None,
) -> _PullRequestLookup:
    """Query and translate one bounded batch of validated GitHub PR URLs.

    Returns
    -------
    _PullRequestLookup
        Available facts and any missing data in this bounded batch.
    """
    result, returncode = await read_github_result(urls, known_defaults=query_defaults)
    batch = translate_results(
        urls,
        result,
        default_branches=default_branches,
        known_defaults=known_defaults,
    )
    return _PullRequestLookup(
        records=batch.records,
        is_partial=batch.is_partial or returncode != 0 or bool(result.errors),
        stack=batch.stack,
        default_branches=batch.default_branches,
    )
