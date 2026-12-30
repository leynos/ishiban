"""Project cached GitHub records onto the browser's Studio contract.

``studio_service`` passes ``RepositoryRecord``, ``IssueRecord`` and
``IssueDetailRecord`` values from ``ishiban/github_facts.py`` through these
functions before a response leaves the service. The functions are synchronous
and never touch the ``RemoteCacheStore``, so projection cannot read or widen
storage. They decode roadmap publications that were already read and clean issue
Markdown. ADR 0021 bars the ``studio_payloads`` layer from importing Falcon, roadmap
queries and stored exports, and this module imports none of them.
"""

import typing as typ

from ishiban import diagnostics
from ishiban.issue_prompt import choose_combined_prompt, clean_issue_markdown
from ishiban.roadmap_picker import decode_publication, picker_fields

if typ.TYPE_CHECKING:
    from ishiban.github_facts import (
        CommentRecord,
        IssueDetailRecord,
        IssueRecord,
        RepositoryRecord,
    )


LOGGER = diagnostics.get_logger(__name__)


def _stored_picker_fields(raw: str | None, fallback: str | None) -> dict[str, object]:
    """Summarize a stored export, and warn when it does not decode.

    Returns
    -------
    dict[str, object]
        Totals and ready tasks, or only the fallback label.
    """
    publication = decode_publication(raw)
    if raw and publication is None:
        LOGGER.warning("Roadmap summary unavailable category=malformed_export")
    return picker_fields(publication, fallback)


def repository_payload(record: RepositoryRecord) -> dict[str, object]:
    """Describe one linked repository with its derived roadmap progress.

    Returns
    -------
    dict[str, object]
        CamelCase JSON-ready repository descriptor.
    """
    return {
        "repository": record.repository,
        "accessStatus": record.access_status,
        "isPrivate": record.is_private,
        "defaultBranch": record.default_branch,
        "openIssueCount": record.open_issue_count,
        **_stored_picker_fields(record.roadmap_json, record.roadmap_fallback),
        "graphqlRemaining": record.graphql_remaining,
        "graphqlResetAt": record.graphql_reset_at,
    }


def _shared_fields(issue: IssueRecord) -> dict[str, object]:
    """Name the fields that a list row and an issue detail have in common.

    Returns
    -------
    dict[str, object]
        CamelCase JSON-ready issue fields.
    """
    return {
        "repository": issue.repository,
        "issueNumber": issue.issue_number,
        "title": issue.title,
        "state": issue.state,
        "url": issue.url,
        "authorLogin": issue.author_login,
        "milestoneTitle": issue.milestone_title,
        "labels": list(issue.labels),
        "commentCount": issue.comment_count,
        "roadmapAnchors": list(issue.roadmap_anchors),
        "createdAt": issue.created_at,
        "updatedAt": issue.updated_at,
        "isBodyTruncated": issue.is_body_truncated,
        "bodyMarkdown": issue.body_markdown,
    }


def _combined_prompt(issue: IssueRecord) -> str | None:
    """Prefer a proven comment plan, then derive a body plan without storing it.

    Returns
    -------
    str or None
        The combined plan for this issue, if one exists in either source.
    """
    return choose_combined_prompt(issue.body_markdown, issue.coderabbit_prompt_markdown)


def issue_payload(issue: IssueRecord) -> dict[str, object]:
    """Summarize one issue for the list, without the extracted prompt text.

    Returns
    -------
    dict[str, object]
        CamelCase JSON-ready issue summary.
    """
    has_prompt = _combined_prompt(issue) is not None
    return {**_shared_fields(issue), "hasCoderabbitPrompt": has_prompt}


def issue_detail_payload(detail: IssueDetailRecord) -> dict[str, object]:
    """Describe one issue with its comments and cleaned prompt text.

    Returns
    -------
    dict[str, object]
        CamelCase JSON-ready issue detail.
    """
    issue = detail.issue
    combined_prompt = _combined_prompt(issue)
    return {
        **_shared_fields(issue),
        "promptMarkdown": clean_issue_markdown(
            issue.body_markdown,
            combined_agent_prompt=combined_prompt,
        ),
        "commentsSyncedAt": issue.comments_synced_at,
        "coderabbitPromptMarkdown": combined_prompt,
        "comments": [_comment_payload(comment) for comment in detail.comments],
    }


def _comment_payload(comment: CommentRecord) -> dict[str, object]:
    """Describe one cached comment.

    Returns
    -------
    dict[str, object]
        CamelCase JSON-ready comment.
    """
    return {
        "commentId": comment.comment_node_id,
        "authorLogin": comment.author_login,
        "bodyMarkdown": comment.body_markdown,
        "isBodyTruncated": comment.is_body_truncated,
        "hasCombinedAgentPrompt": comment.has_combined_agent_prompt,
        "createdAt": comment.created_at,
        "updatedAt": comment.updated_at,
    }
