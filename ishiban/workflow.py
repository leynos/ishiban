"""Classify workflow stages from explicit PR metadata.

For example, a draft PR titled ``Plan: observe sessions`` is Ready, while a
non-plan draft is Building. Session execution state never enters this module.
Primary-PR selection and target classification live in ``ishiban.primary_pr``.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import PullRequest


@dc.dataclass(frozen=True, slots=True)
class StageDecision:
    """A product stage and the evidence used to select it."""

    stage: str
    reason: str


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
        return _classify_multiple_live(live)
    return _classify_terminal({pr.status for pr in prs})


def _classify_terminal(states: set[str]) -> StageDecision:
    """Classify completed PR evidence; a merged PR wins over abandoned closes.

    Returns
    -------
    StageDecision
        Merged when at least one PR merged, closed when all closed, else unknown.
    """
    if states == {"merged"}:
        return StageDecision("merged", "All associated PRs are merged.")
    if states == {"merged", "closed"}:
        return StageDecision(
            "merged",
            "At least one associated PR is merged and no active PR remains.",
        )
    if states == {"closed"}:
        return StageDecision("closed", "Associated PRs are closed without merge.")
    return StageDecision(
        "unclassified", "PR lifecycle metadata is incomplete or conflicting."
    )


def _is_non_plan_open(pr: PullRequest) -> bool:
    """Return whether an active PR is confirmed open and not a ``Plan:`` PR.

    Returns
    -------
    bool
        ``True`` when the PR is open with a known title lacking ``Plan:``.
    """
    return (
        pr.status == "open"
        and pr.title is not None
        and not pr.title.startswith("Plan:")
    )


def _classify_multiple_live(live: cabc.Sequence[PullRequest]) -> StageDecision:
    """Classify multiple active PRs; any confirmed non-plan open PR is Refining.

    Returns
    -------
    StageDecision
        Refine when at least one non-plan active PR is open, else unclassified.
    """
    if any(_is_non_plan_open(pr) for pr in live):
        return StageDecision(
            "refine", "At least one non-plan active PR is ready for review."
        )
    return StageDecision("unclassified", "Multiple active PR associations.")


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
