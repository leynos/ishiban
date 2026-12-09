"""Bounded read-only GitHub GraphQL pull-request metadata lookup.

For example, ``read_pull_requests(urls)`` queries at most forty validated
GitHub PR selections per request, preserving successful facts when a batch
returns partial data or fails. Repository default branches are cached via
``DefaultBranchCache`` so repeated refreshes avoid redundant
``defaultBranchRef`` selections.
"""

import asyncio
import typing as typ

import msgspec

from ishiban.default_branch_cache import (
    PR_URL,
    DefaultBranchCache,
    pr_repository,
)
from ishiban.domain import PullRequest
from ishiban.lody_process_cleanup import child
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = [
    "PR_URL",
    "DefaultBranchCache",
    "GitHubDefaultBranchRef",
    "GitHubError",
    "GitHubPR",
    "GitHubRepository",
    "GitHubResult",
    "GitHubStackFacts",
    "_PullRequestLookup",
    "pr_repository",
    "read_pull_requests",
]

MAX_GITHUB_BYTES = 2_097_152


class GitHubPR(msgspec.Struct, rename="camel"):
    """Bounded classification and inspector fields read from a GitHub PR."""

    title: str
    state: str
    is_draft: bool
    base_ref_name: str | None = None
    head_ref_name: str | None = None
    is_cross_repository: bool | None = None
    merged_at: str | None = None


class GitHubDefaultBranchRef(msgspec.Struct, rename="camel"):
    """Default branch ref read alongside one GitHub repository selection."""

    name: str | None = None


class GitHubRepository(msgspec.Struct, rename="camel"):
    """Bounded repository and PR fields returned for one GraphQL alias."""

    default_branch_ref: GitHubDefaultBranchRef | None = None
    pull_request: GitHubPR | None = None


class GitHubStackFacts(msgspec.Struct, rename="camel"):
    """Inspector and collector stack facts; absent fields prove no edge."""

    base_ref_name: str | None
    head_ref_name: str | None
    is_cross_repository: bool | None
    merged_at: str | None


class GitHubError(msgspec.Struct):
    """Retain an error marker while ignoring its potentially private fields."""


class GitHubResult(msgspec.Struct):
    """GraphQL data with optional failures; errors are never logged verbatim."""

    data: dict[str, GitHubRepository | None] | None = None
    errors: list[GitHubError] | None = None


class _PullRequestLookup(msgspec.Struct):
    """Carry available PR facts and an explicit partial-result marker."""

    records: dict[str, PullRequest]
    is_partial: bool
    stack: dict[str, GitHubStackFacts] | None = None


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
    is_partial = False
    for start in range(0, len(urls), 40):
        batch = [url for url in urls[start : start + 40] if PR_URL.fullmatch(url)]
        if batch:
            try:
                lookup = await _read_pr_batch(batch, default_branches=default_branches)
            except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
                is_partial = True
                continue
            results.update(lookup.records)
            stack.update(lookup.stack or {})
            is_partial |= lookup.is_partial
    return _PullRequestLookup(records=results, is_partial=is_partial, stack=stack)


async def _read_pr_batch(
    urls: list[str],
    *,
    default_branches: DefaultBranchCache | None = None,
) -> _PullRequestLookup:
    """Query one bounded batch of validated GitHub PR URLs.

    Returns
    -------
    _PullRequestLookup
        Available facts and any missing data in this bounded batch.

    Raises
    ------
    ProtocolError
        If required pipes are unavailable or the response exceeds its bound.
    """
    fields = _batch_fields(urls, default_branches)
    request = msgspec.json.encode({"query": "query {" + " ".join(fields) + "}"})
    async with (
        asyncio.timeout(45),
        child(("gh", "api", "graphql", "--input", "-")) as process,
    ):
        if process.stdin is None or process.stdout is None:
            message = "GitHub CLI pipes are unavailable."
            raise ProtocolError(message)
        process.stdin.write(request)
        await process.stdin.drain()
        process.stdin.close()
        chunks = bytearray()
        while block := await process.stdout.read(65_536):
            chunks.extend(block)
            if len(chunks) > MAX_GITHUB_BYTES:
                message = "GitHub response exceeds its bound."
                raise ProtocolError(message)
        output = bytes(chunks)
        returncode = await process.wait()
    result = msgspec.json.decode(output, type=GitHubResult)
    lookup = _pr_results(urls, result, default_branches=default_branches)
    return _PullRequestLookup(
        records=lookup.records,
        is_partial=lookup.is_partial or returncode != 0 or bool(result.errors),
        stack=lookup.stack,
    )


def _is_cached_default_branch(
    repo: str | None, default_branches: DefaultBranchCache | None
) -> bool:
    """Report whether one repository already has a fresh cached default branch.

    Returns
    -------
    bool
        ``True`` when ``repo`` has a live default-branch entry in the cache.
    """
    if repo is None or default_branches is None:
        return False
    return default_branches.get(repo) is not None


def _batch_fields(
    urls: list[str], default_branches: DefaultBranchCache | None
) -> list[str]:
    """Select ``defaultBranchRef`` at most once per uncached repository.

    Returns
    -------
    list[str]
        GraphQL field selections for each validated PR in the batch.
    """
    requested_defaults: set[str] = set()
    fields: list[str] = []
    for index, url in enumerate(urls):
        repo = pr_repository(url)
        needs_default = repo is not None and repo not in requested_defaults
        include_default = needs_default and not _is_cached_default_branch(
            repo, default_branches
        )
        if include_default and repo is not None:
            requested_defaults.add(repo)
        fields.append(_pr_field(index, url, include_default_branch=include_default))
    return fields


def _pr_field(index: int, url: str, *, include_default_branch: bool = True) -> str:
    """Build a GraphQL selection only from a validated repository URL.

    Returns
    -------
    str
        A GraphQL repository selection with one PR and optional default branch.

    Raises
    ------
    ProtocolError
        If the URL is not an allowed GitHub pull request.
    """
    match = PR_URL.fullmatch(url)
    if match is None:
        message = "Invalid GitHub PR URL."
        raise ProtocolError(message)
    owner, repository, number = match.groups()
    default_selection = "defaultBranchRef{name} " if include_default_branch else ""
    return (
        f'p{index}:repository(owner:"{owner}",name:"{repository}")'
        f"{{{default_selection}pullRequest(number:{number}){{title state isDraft "
        "baseRefName headRefName isCrossRepository mergedAt}}"
    )


def _pr_results(
    urls: list[str],
    result: GitHubResult,
    *,
    default_branches: DefaultBranchCache | None = None,
) -> _PullRequestLookup:
    """Normalize GitHub lifecycle states without leaking response internals.

    Returns
    -------
    _PullRequestLookup
        Known records and a marker for inaccessible or absent items.
    """
    records: dict[str, PullRequest] = {}
    stack: dict[str, GitHubStackFacts] = {}
    is_partial = result.data is None
    repositories = result.data or {}
    batch_defaults = _record_batch_defaults(urls, repositories, default_branches)
    for index, url in enumerate(urls):
        repository = repositories.get(f"p{index}")
        pr = repository.pull_request if repository is not None else None
        if pr is None:
            is_partial = True
            continue
        default_branch = _resolve_default_branch(url, batch_defaults, default_branches)
        records[url] = _to_pull_request(url, pr, default_branch)
        stack[url] = GitHubStackFacts(
            base_ref_name=pr.base_ref_name,
            head_ref_name=pr.head_ref_name,
            is_cross_repository=pr.is_cross_repository,
            merged_at=pr.merged_at,
        )
    return _PullRequestLookup(records=records, is_partial=is_partial, stack=stack)


def _record_batch_defaults(
    urls: list[str],
    repositories: cabc.Mapping[str, GitHubRepository | None],
    default_branches: DefaultBranchCache | None,
) -> dict[str, str]:
    """Capture returned repository default branches before per-PR filtering.

    Returns
    -------
    dict[str, str]
        Default branch names discovered in this batch, keyed by ``owner/repo``.
    """
    discovered: dict[str, str] = {}
    for index, url in enumerate(urls):
        repo = pr_repository(url)
        branch = _default_branch_name(repositories.get(f"p{index}"))
        if repo is None or branch is None:
            continue
        discovered[repo] = branch
        if default_branches is not None:
            default_branches.remember(repo, branch)
    return discovered


def _resolve_default_branch(
    url: str,
    batch_defaults: cabc.Mapping[str, str],
    default_branches: DefaultBranchCache | None,
) -> str | None:
    """Resolve one PR's repository default branch from batch or cache.

    Returns
    -------
    str or None
        The known repository default branch, or ``None`` if uncached.
    """
    repo = pr_repository(url)
    if repo is None:
        return None
    if repo in batch_defaults:
        return batch_defaults[repo]
    return default_branches.get(repo) if default_branches is not None else None


def _default_branch_name(repository: GitHubRepository | None) -> str | None:
    """Return a nonempty default branch name when GitHub supplied one.

    Returns
    -------
    str or None
        The repository's default branch name, or ``None`` when unavailable.
    """
    if repository is None or repository.default_branch_ref is None:
        return None
    return (repository.default_branch_ref.name or "").strip() or None


def _to_pull_request(
    url: str, pr: GitHubPR, default_branch_name: str | None
) -> PullRequest:
    """Convert one validated GraphQL pull request into a domain record.

    Returns
    -------
    PullRequest
        Normalized lifecycle status, title, base ref, and default branch name.
    """
    status = pr.state.lower()
    if status == "open" and pr.is_draft:
        status = "draft"
    return PullRequest(
        url=url,
        status=status,
        title=pr.title,
        base_ref_name=pr.base_ref_name or None,
        default_branch_name=default_branch_name,
    )
