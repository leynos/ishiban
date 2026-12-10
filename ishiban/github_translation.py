"""Translate decoded GitHub results into domain and projection facts.

For example, ``translate_results`` normalizes lifecycle states and maps stack
fields into ``PullRequestStackFacts`` without performing I/O.
"""

import dataclasses as dc
import datetime as dt
import re
import typing as typ

import msgspec

from ishiban.default_branch_cache import resolve_default_branch
from ishiban.domain import PullRequest, PullRequestStackFacts
from ishiban.github_reviews import has_unpushed_coderabbit_review
from ishiban.pr_identity import pr_repository

if typ.TYPE_CHECKING:
    from ishiban.github_transport import GitHubPR, GitHubRepository, GitHubResult

_ISO_UTC_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\Z")


class GitHubStackFacts(msgspec.Struct, rename="camel"):
    """Inspector and collector stack facts; absent fields prove no edge."""

    base_ref_name: str | None
    head_ref_name: str | None
    is_cross_repository: bool | None
    merged_at: str | None


@dc.dataclass(frozen=True, slots=True)
class TranslatedBatch:
    """Carry one batch's normalized PR records and observed defaults."""

    records: dict[str, PullRequest]
    stack: dict[str, GitHubStackFacts]
    default_branches: dict[str, str]
    is_partial: bool


def to_domain_stack_facts(url: str, facts: GitHubStackFacts) -> PullRequestStackFacts:
    """Translate adapter facts into domain-owned stack and merge values.

    For example, a cross-repository flag becomes an explicit same-repository
    marker, and an invalid merge timestamp becomes ``None`` rather than raising.

    Returns
    -------
    PullRequestStackFacts
        Repository identity, branch refs, same-repository marker, merge epoch.
    """
    same_repository = (
        None if facts.is_cross_repository is None else not facts.is_cross_repository
    )
    return PullRequestStackFacts(
        repository=pr_repository(url),
        base_ref_name=facts.base_ref_name,
        head_ref_name=facts.head_ref_name,
        is_same_repository=same_repository,
        merged_at_epoch=_merge_epoch(facts.merged_at),
    )


def _merge_epoch(value: str | None) -> float | None:
    """Parse a strict ISO-8601 UTC timestamp into POSIX epoch seconds.

    Returns
    -------
    float or None
        Epoch seconds when the timestamp is valid, or ``None`` otherwise.
    """
    if value is None or _ISO_UTC_PATTERN.fullmatch(value) is None:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.timestamp()


def translate_results(
    urls: list[str],
    result: GitHubResult,
    *,
    known_defaults: dict[str, str] | None = None,
) -> TranslatedBatch:
    """Normalize GitHub lifecycle states without cache or I/O dependencies.

    Returns
    -------
    TranslatedBatch
        Known records, stack facts, observed defaults and a partial marker.
    """
    records: dict[str, PullRequest] = {}
    stack: dict[str, GitHubStackFacts] = {}
    is_partial = result.data is None
    repositories = result.data or {}
    batch_defaults = _record_batch_defaults(urls, repositories)
    for index, url in enumerate(urls):
        repository = repositories.get(f"p{index}")
        pr = repository.pull_request if repository is not None else None
        if pr is None:
            is_partial = True
            continue
        default_branch = resolve_default_branch(
            url,
            batch_defaults,
            None,
            known_defaults=known_defaults,
        )
        records[url] = _to_pull_request(url, pr, default_branch)
        stack[url] = GitHubStackFacts(
            base_ref_name=pr.base_ref_name,
            head_ref_name=pr.head_ref_name,
            is_cross_repository=pr.is_cross_repository,
            merged_at=pr.merged_at,
        )
    return TranslatedBatch(
        records=records,
        stack=stack,
        default_branches=batch_defaults,
        is_partial=is_partial,
    )


def _record_batch_defaults(
    urls: list[str],
    repositories: dict[str, GitHubRepository | None],
) -> dict[str, str]:
    """Capture returned repository default branches before per-PR filtering.

    The caller owns cache writes; this read path only reports what it observed.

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
    return discovered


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
    has_coderabbit_review = has_unpushed_coderabbit_review(
        pr_state=pr.state,
        head_ref_oid=pr.head_ref_oid,
        reviews=pr.reviews,
    )
    return PullRequest(
        url=url,
        status=status,
        title=pr.title,
        base_ref_name=pr.base_ref_name or None,
        default_branch_name=default_branch_name,
        has_coderabbit_review=has_coderabbit_review,
    )
