"""Typed GitHub facts shared by response decoding, the cache and Studio reads.

These values carry no transport, SQL or HTTP type. Decoders produce the ``Facts``
types, the remote cache returns the ``Record`` types, and Studio decides how a
record appears in a response.
"""

import dataclasses as dc
import typing as typ


@dc.dataclass(frozen=True, slots=True)
class IssueFacts:
    """One decoded GitHub issue, ready for a bounded cache write."""

    repository: str
    issue_number: int
    node_id: str
    title: str
    state: str
    url: str
    body_markdown: str
    comment_count: int
    created_at: str
    updated_at: str
    fetched_at: str
    author_login: str | None = None
    milestone_title: str | None = None
    labels: tuple[str, ...] = ()
    roadmap_anchors: tuple[str, ...] = ()
    coderabbit_prompt_markdown: str | None = None
    coderabbit_comment_id: str | None = None
    comments_synced_at: str | None = None


@dc.dataclass(frozen=True, slots=True)
class CommentFacts:
    """One decoded issue comment, ready for a bounded cache write."""

    comment_node_id: str
    author_login: str | None
    body_markdown: str
    has_combined_agent_prompt: bool
    created_at: str
    updated_at: str
    fetched_at: str


@dc.dataclass(frozen=True, slots=True)
class IssueRecord:
    """One cached issue as last observed, including its truncation evidence."""

    repository: str
    issue_number: int
    title: str
    state: str
    url: str
    author_login: str | None
    milestone_title: str | None
    labels: tuple[str, ...]
    body_markdown: str
    is_body_truncated: bool
    comment_count: int
    comments_synced_at: str | None
    coderabbit_prompt_markdown: str | None
    roadmap_anchors: tuple[str, ...]
    created_at: str
    updated_at: str


@dc.dataclass(frozen=True, slots=True)
class CommentRecord:
    """One cached comment as last observed."""

    comment_node_id: str
    author_login: str | None
    body_markdown: str
    is_body_truncated: bool
    has_combined_agent_prompt: bool
    created_at: str
    updated_at: str


@dc.dataclass(frozen=True, slots=True)
class IssueDetailRecord:
    """One cached issue with its comments in creation order."""

    issue: IssueRecord
    comments: tuple[CommentRecord, ...]


@dc.dataclass(frozen=True, slots=True)
class RepositoryRecord:
    """Cached access and publication evidence for one linked repository.

    ``roadmap_json`` is present only for an accessible repository, so a caller
    cannot reveal the plan of a repository it may no longer read.
    """

    repository: str
    access_status: str
    is_private: bool
    default_branch: str | None
    open_issue_count: int
    roadmap_json: str | None
    roadmap_fallback: str | None
    graphql_remaining: int | None
    graphql_reset_at: str | None


@dc.dataclass(frozen=True, slots=True)
class RepositoryAccess:
    """The access decision for one repository after reading installations."""

    installation_id: int | None
    status: str


class GraphqlQuota(typ.Protocol):
    """Remaining GraphQL points, whichever client reported them."""

    @property
    def remaining(self) -> int | None:
        """Points left in the window, or None when GitHub omitted them."""

    @property
    def reset_at(self) -> str | None:
        """When the window resets."""


@dc.dataclass(frozen=True, slots=True)
class IssueQueryFilters:
    """Optional in-memory filters applied to cached repository issues."""

    label: str | None = None
    query: str | None = None


def matches_issue_filters(
    issue: IssueRecord, filters: IssueQueryFilters | None
) -> bool:
    """Return whether one cached issue matches optional label and text filters.

    Returns
    -------
    bool
        ``True`` when the issue satisfies all supplied filters.
    """
    if filters is None:
        return True
    labels = [label.lower() for label in issue.labels]
    if filters.label and filters.label.strip().lower() not in labels:
        return False
    if filters.query:
        return filters.query.strip().lower() in _search_text(issue)
    return True


def _search_text(issue: IssueRecord) -> str:
    """Build the normalized search surface from one cached issue.

    Returns
    -------
    str
        Lowercase number, title, body and labels.
    """
    return " ".join((
        f"#{issue.issue_number}",
        issue.title,
        issue.body_markdown,
        *issue.labels,
    )).lower()
