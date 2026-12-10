"""Classify workflow stages and primary-PR target branches from PR metadata.

For example, a draft PR titled ``Plan: observe sessions`` is Ready, while a
non-plan draft is Building. Session execution state never enters this module.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import PullRequest, PullRequestStackFacts

DEFAULT_BRANCH_FALLBACK = "main"


@dc.dataclass(frozen=True, slots=True)
class StageDecision:
    """A product stage and the evidence used to select it."""

    stage: str
    reason: str


@dc.dataclass(frozen=True, slots=True)
class PrimaryPrTarget:
    """Explicit target-branch facts for a session's primary pull request."""

    url: str | None = None
    base_ref_name: str | None = None
    default_branch_name: str | None = None
    targets_non_default_branch: bool = False


@dc.dataclass(frozen=True, slots=True)
class RetainedPrTarget:
    """Persisted primary-PR target facts for a possibly terminal PR."""

    url: str
    base_ref_name: str
    default_branch_name: str | None = None
    targets_non_default_branch: bool | None = None


def classify(prs: list[PullRequest]) -> StageDecision:
    """Return the stage justified by a complete catalogue association.

    Returns
    -------
    StageDecision
        The stage justified by the associated PR facts.

    Examples
    --------
    >>> classify([]).stage
    'planning'
    """
    if not prs:
        return StageDecision("planning", "Catalogue confirms no associated PR.")
    if any(pr.status not in {"draft", "open", "merged", "closed"} for pr in prs):
        return StageDecision(
            "unclassified", "PR lifecycle metadata is incomplete or conflicting."
        )
    live = [pr for pr in prs if pr.status in {"draft", "open"}]
    if len(live) == 1:
        return _classify_live(live[0])
    if live:
        return StageDecision("unclassified", "Multiple active PR associations.")
    return _classify_terminal({pr.status for pr in prs})


def select_primary_pr(
    prs: cabc.Sequence[PullRequest],
    stack_facts: cabc.Mapping[str, PullRequestStackFacts] | None = None,
) -> PullRequest | None:
    """Choose the primary PR by proven stack tips, then lifecycle and URL.

    For example, a dependent PR targeting a prerequisite's head branch wins
    over its prerequisite; without stack facts, an active PR wins over a
    merged prerequisite.

    Returns
    -------
    PullRequest or None
        The selected primary pull request, or ``None`` when none are supplied.

    Examples
    --------
    >>> select_primary_pr([]) is None
    True
    """
    if not prs:
        return None
    facts = stack_facts or {}
    tips = [pr for pr in prs if _is_stack_tip(pr, prs, facts)]
    candidates = tips or list(prs)
    return min(candidates, key=lambda pr: _primary_rank_key(pr, facts))


def classify_primary_pr_target(
    prs: cabc.Sequence[PullRequest],
    stack_facts: cabc.Mapping[str, PullRequestStackFacts] | None = None,
    *,
    repository_default: str | None = None,
) -> PrimaryPrTarget:
    """Determine whether the primary PR targets a branch other than default.

    An absent or blank base branch never fabricates a non-default target.
    When the repository default branch is unavailable, ``main`` is used as
    the expected default target. A fresh repository default from the shared
    cache supplies the default only when the selected PR omits one.

    Returns
    -------
    PrimaryPrTarget
        Base ref, repository default branch, and non-default target flag.

    Examples
    --------
    >>> classify_primary_pr_target([]).targets_non_default_branch
    False
    """
    primary = select_primary_pr(prs, stack_facts)
    if primary is None:
        return PrimaryPrTarget()
    base_ref = _clean_branch_name(primary.base_ref_name)
    default_branch = _clean_branch_name(
        primary.default_branch_name
    ) or _clean_branch_name(repository_default)
    if base_ref is None:
        return PrimaryPrTarget(url=primary.url, default_branch_name=default_branch)
    expected_default = default_branch or DEFAULT_BRANCH_FALLBACK
    return PrimaryPrTarget(
        url=primary.url,
        base_ref_name=base_ref,
        default_branch_name=default_branch,
        targets_non_default_branch=_targets_non_default(base_ref, expected_default),
    )


def retain_primary_pr_target(
    previous: RetainedPrTarget | None,
    current: PrimaryPrTarget,
    *,
    has_pull_requests: bool,
) -> PrimaryPrTarget:
    """Return fresh target facts, retaining them for the same primary PR.

    A catalogue refresh that omits a terminal PR's base ref may reuse persisted
    facts only while that PR remains primary. A refreshed repository default
    reclassifies the retained base; otherwise the persisted default and flag
    are reused.

    Returns
    -------
    PrimaryPrTarget
        Fresh facts, or the retained base with its current classification.
    """
    if not _can_retain_primary(previous, current, has_pull_requests=has_pull_requests):
        return current
    if current.default_branch_name is not None:
        return PrimaryPrTarget(
            current.url,
            previous.base_ref_name,
            current.default_branch_name,
            _targets_non_default(previous.base_ref_name, current.default_branch_name),
        )
    return PrimaryPrTarget(
        current.url,
        previous.base_ref_name,
        previous.default_branch_name,
        previous.targets_non_default_branch
        if previous.targets_non_default_branch is not None
        else current.targets_non_default_branch,
    )


def _can_retain_primary(
    previous: RetainedPrTarget | None,
    current: PrimaryPrTarget,
    *,
    has_pull_requests: bool,
) -> typ.TypeIs[RetainedPrTarget]:
    """Report whether persisted facts describe the current primary PR.

    Returns
    -------
    bool
        ``True`` when the same PR is primary and the refresh omitted its base.
    """
    return (
        previous is not None
        and current.base_ref_name is None
        and has_pull_requests
        and current.url is not None
        and previous.url == current.url
    )


def _targets_non_default(base_ref: str, default_branch: str) -> bool:
    """Report whether one base ref differs from its expected default branch.

    Returns
    -------
    bool
        ``True`` when the base ref names a non-default target.
    """
    return base_ref != default_branch


def _clean_branch_name(value: str | None) -> str | None:
    """Return a trimmed nonempty branch name, or ``None`` when unavailable.

    Returns
    -------
    str or None
        Normalized branch name if present and non-blank.
    """
    return (value or "").strip() or None


def _is_prerequisite(
    lower: PullRequest,
    upper: PullRequest,
    facts: cabc.Mapping[str, PullRequestStackFacts],
) -> bool:
    """Accept stack edges only for same-repository, non-forked pull requests.

    Returns
    -------
    bool
        ``True`` when ``upper`` demonstrably targets ``lower``'s head branch.
    """
    lower_facts = facts.get(lower.url)
    upper_facts = facts.get(upper.url)
    if not _has_local_stack_facts(lower_facts) or not _has_local_stack_facts(
        upper_facts
    ):
        return False
    if (
        lower_facts.repository is None
        or lower_facts.repository != upper_facts.repository
    ):
        return False
    lower_head = lower_facts.head_ref_name
    return bool(lower_head) and lower_head == upper_facts.base_ref_name


def _has_local_stack_facts(
    facts: PullRequestStackFacts | None,
) -> typ.TypeIs[PullRequestStackFacts]:
    """Require an explicit non-fork fact before trusting branch equality.

    Returns
    -------
    bool
        ``True`` when stack facts explicitly confirm a same-repository PR.
    """
    return facts is not None and facts.is_same_repository is True


def _is_stack_tip(
    pr: PullRequest,
    prs: cabc.Sequence[PullRequest],
    facts: cabc.Mapping[str, PullRequestStackFacts],
) -> bool:
    """Exclude a PR only when another associated PR depends on it.

    Returns
    -------
    bool
        ``True`` when no other associated PR targets this PR's head branch.
    """
    return not any(
        other.url != pr.url and _is_prerequisite(pr, other, facts) for other in prs
    )


_LIFECYCLE_RANK = {"open": 2, "draft": 2, "merged": 1}


def _lifecycle_rank(status: str) -> int:
    """Rank active PRs ahead of merged prerequisites and closed exits.

    Returns
    -------
    int
        Descending priority weight for primary PR selection.
    """
    return _LIFECYCLE_RANK.get(status, 0)


def _primary_rank_key(
    pr: PullRequest, facts: cabc.Mapping[str, PullRequestStackFacts]
) -> tuple[int, int, float, str]:
    """Build a deterministic sort key matching inspector stack-top selection.

    Returns
    -------
    tuple[int, int, float, str]
        Key ordering active PRs first, newest valid merge time next, then URL.
    """
    pr_facts = facts.get(pr.url)
    merged_at = pr_facts.merged_at_epoch if pr_facts is not None else None
    has_merge_time = 0 if merged_at is not None else 1
    merge_sort = -merged_at if merged_at is not None else 0.0
    return (-_lifecycle_rank(pr.status), has_merge_time, merge_sort, pr.url)


def _classify_terminal(states: set[str]) -> StageDecision:
    """Classify completed PR evidence; for example, mixed exits stay unknown.

    Returns
    -------
    StageDecision
        Merged, closed, or unclassified for conflicting terminal lifecycles.
    """
    if len(states) == 1:
        status = next(iter(states))
        terminal_reasons = {
            "merged": "All associated PRs are merged.",
            "closed": "Associated PRs are closed without merge.",
        }
        if status in terminal_reasons:
            return StageDecision(status, terminal_reasons[status])
    return StageDecision(
        "unclassified", "PR lifecycle metadata is incomplete or conflicting."
    )


def _classify_live(pr: PullRequest) -> StageDecision:
    """Classify one active PR; for example, an untitled draft stays unknown.

    Returns
    -------
    StageDecision
        Ready, Building, Refine, or an explicit unknown classification.
    """
    if pr.title is None:
        return StageDecision(
            "unclassified",
            "PR title lookup unavailable; Plan prefix cannot be checked.",
        )
    if pr.title.startswith("Plan:"):
        return StageDecision("ready", "Associated PR title has the Plan: prefix.")
    if pr.status == "draft":
        return StageDecision("building", "Non-plan PR is a draft.")
    return StageDecision("refine", "Non-plan PR is ready for review.")
