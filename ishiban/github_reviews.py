"""Evaluate GitHub pull-request reviews for unpushed CodeRabbit feedback.

For example, ``has_unpushed_coderabbit_review(...)`` returns ``True`` only
when an open or draft pull request has a completed CodeRabbit review pinned
to its current ``headRefOid`` commit, clearing automatically after a push.
"""

import msgspec

__all__ = [
    "CODERABBIT_LOGINS",
    "CODERABBIT_REVIEW_AUTHOR",
    "IGNORED_REVIEW_STATES",
    "MAX_PR_REVIEWS",
    "GitHubActor",
    "GitHubCommit",
    "GitHubReview",
    "GitHubReviewConnection",
    "has_unpushed_coderabbit_review",
]

CODERABBIT_LOGINS = frozenset({"coderabbitai", "coderabbitai[bot]"})
#: GitHub GraphQL ``PullRequest.reviews(author:)`` login for the CodeRabbit App.
CODERABBIT_REVIEW_AUTHOR = "coderabbitai[bot]"
IGNORED_REVIEW_STATES = frozenset({"PENDING", "DISMISSED"})
MAX_PR_REVIEWS = 10


class GitHubActor(msgspec.Struct, rename="camel"):
    """Bounded author login read from one GraphQL pull-request review."""

    login: str | None = None


class GitHubCommit(msgspec.Struct, rename="camel"):
    """Bounded commit OID read from one GraphQL pull-request review."""

    oid: str | None = None


class GitHubReview(msgspec.Struct, rename="camel"):
    """Bounded pull-request review node used to detect CodeRabbit feedback."""

    author: GitHubActor | None = None
    commit: GitHubCommit | None = None
    state: str | None = None


class GitHubReviewConnection(msgspec.Struct, rename="camel"):
    """Bounded GraphQL connection of recent pull-request review nodes."""

    nodes: list[GitHubReview | None] | None = None


def _normalized_review_text(value: str | None) -> str:
    """Compare optional provider fields after trimming and case folding.

    Returns
    -------
    str
        Lowercase field value, or an empty string when the field is absent.
    """
    return value.strip().lower() if value is not None else ""


def _is_coderabbit_review_for_head(review: GitHubReview, head_oid: str) -> bool:
    """Return ``True`` when one review is a completed CodeRabbit review at ``head_oid``.

    Returns
    -------
    bool
        ``True`` if authored by CodeRabbit, neither pending nor dismissed,
        and attached to ``head_oid``.
    """
    author = review.author
    commit = review.commit
    if author is None or commit is None:
        return False
    login = _normalized_review_text(author.login)
    if login not in CODERABBIT_LOGINS:
        return False
    state = _normalized_review_text(review.state).upper()
    if not state or state in IGNORED_REVIEW_STATES:
        return False
    commit_oid = _normalized_review_text(commit.oid)
    return bool(commit_oid) and commit_oid == head_oid


def has_unpushed_coderabbit_review(
    *,
    pr_state: str,
    head_ref_oid: str | None,
    reviews: GitHubReviewConnection | None,
) -> bool:
    """Report whether an active PR has a CodeRabbit review with no pushes since.

    Only ``OPEN`` pull requests (including drafts, which GitHub GraphQL reports
    with ``state == "OPEN"``) qualify. Comparing ``review.commit.oid`` against
    ``head_ref_oid`` stays exact across pushes and force-pushes without clock
    skew.

    Returns
    -------
    bool
        ``True`` when an active PR has a completed CodeRabbit review on its
        current head commit.

    Examples
    --------
    >>> review = GitHubReview(
    ...     author=GitHubActor(login="coderabbitai"),
    ...     commit=GitHubCommit(oid="abc123"),
    ...     state="COMMENTED",
    ... )
    >>> has_unpushed_coderabbit_review(
    ...     pr_state="OPEN",
    ...     head_ref_oid="abc123",
    ...     reviews=GitHubReviewConnection(nodes=[review]),
    ... )
    True
    """
    if pr_state.strip().lower() != "open":
        return False
    head_oid = (head_ref_oid or "").strip().lower()
    if not head_oid or reviews is None:
        return False
    if not reviews.nodes:
        return False
    return any(
        _is_coderabbit_review_for_head(review, head_oid)
        for review in reviews.nodes
        if review is not None
    )
