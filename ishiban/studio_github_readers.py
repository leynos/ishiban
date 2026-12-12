"""GraphQL issue decoders and cache readers for Ishiban Issue Studio."""

import dataclasses as dc
import json
import typing as typ

import sqlalchemy as sa

from ishiban.issue_prompt import (
    clean_issue_markdown,
    extract_combined_agent_prompt,
    extract_roadmap_anchors,
)
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST, RemoteCacheStore
from ishiban.storage.remote_cache_queries import CachedCommentWrite, CachedIssueWrite

if typ.TYPE_CHECKING:
    from ishiban.github_app_auth import InstallationInfo
    from ishiban.github_app_http import GitHubRateLimitSnapshot

ISSUES_LIST_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    issues(first: 50, states: OPEN, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        id number title state url body createdAt updatedAt
        author { login }
        milestone { title }
        labels(first: 20) { nodes { name } }
        comments { totalCount }
      }
    }
  }
}
"""
ISSUE_DETAIL_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      id number title state url body createdAt updatedAt
      author { login }
      milestone { title }
      labels(first: 20) { nodes { name } }
      comments(last: 20) {
        totalCount
        nodes { id author { login } createdAt updatedAt body }
      }
    }
  }
}
"""


def classify_repo_access(
    repository: str,
    info: InstallationInfo | None,
    selected_repos: dict[int, set[str]],
) -> tuple[int | None, str]:
    """Determine ``(installation_id, access_status)`` for one workspace repository.

    Returns
    -------
    tuple[int | None, str]
        Installation ID (if linked) and normalized access status token.
    """
    if info is None:
        return None, "not_installed"
    if info.is_suspended:
        return info.installation_id, "suspended"
    if info.repository_selection == "selected":
        allowed = selected_repos.get(info.installation_id, set())
        if repository not in allowed:
            return None, "not_installed"
    return info.installation_id, "accessible"


def _field(value: object, key: str) -> str | None:
    """Read a nullable nested string such as an author's login.

    Returns
    -------
    str or None
        Field text when present.
    """
    return str(value.get(key)) if isinstance(value, dict) and value.get(key) else None


def issue_from_graphql_node(
    repository: str,
    node: dict[str, object],
    fetched_at: str,
) -> CachedIssueWrite:
    """Convert one GraphQL ``Issue`` JSON object into :class:`CachedIssueWrite`.

    Returns
    -------
    CachedIssueWrite
        Normalized cache-ready issue payload.
    """
    title = str(node.get("title") or "")
    body = str(node.get("body") or "")
    labels_obj = node.get("labels")
    label_nodes = labels_obj.get("nodes") if isinstance(labels_obj, dict) else []
    labels = tuple(
        str(item.get("name"))
        for item in (label_nodes if isinstance(label_nodes, list) else [])
        if isinstance(item, dict) and item.get("name") is not None
    )
    comments_obj = node.get("comments")
    total_comments = (
        int(str(comments_obj.get("totalCount")))
        if isinstance(comments_obj, dict)
        and isinstance(comments_obj.get("totalCount"), int)
        else 0
    )
    state = "closed" if node.get("state") == "CLOSED" else "open"
    number_val = node.get("number")
    issue_number = number_val if isinstance(number_val, int) else 0
    return CachedIssueWrite(
        repository=repository.lower(),
        issue_number=issue_number,
        node_id=str(node.get("id") or f"{repository}#{issue_number}"),
        title=title,
        state=state,
        url=str(
            node.get("url") or f"https://github.com/{repository}/issues/{issue_number}"
        ),
        body_markdown=body,
        comment_count=max(0, total_comments),
        created_at=str(node.get("createdAt") or fetched_at),
        updated_at=str(node.get("updatedAt") or fetched_at),
        fetched_at=fetched_at,
        author_login=_field(node.get("author"), "login"),
        milestone_title=_field(node.get("milestone"), "title"),
        labels=labels,
        roadmap_anchors=extract_roadmap_anchors(title, body),
    )


def decode_graphql_comments(
    issue_node: dict[str, object], fetched_at: str
) -> tuple[list[CachedCommentWrite], str | None, str | None]:
    """Decode GraphQL comments and return the newest CodeRabbit combined prompt.

    Returns
    -------
    tuple[list[CachedCommentWrite], str | None, str | None]
        Comment rows, extracted combined prompt, and its comment node ID.
    """
    comments_obj = issue_node.get("comments")
    raw_nodes = comments_obj.get("nodes") if isinstance(comments_obj, dict) else []
    writes: list[CachedCommentWrite] = []
    cr_prompt: str | None = None
    cr_comment_id: str | None = None
    for item in raw_nodes if isinstance(raw_nodes, list) else []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        cid = str(item.get("id"))
        body = str(item.get("body") or "")
        login = _field(item.get("author"), "login")
        extracted = (
            extract_combined_agent_prompt(body)
            if login in {"coderabbitai", "coderabbitai[bot]"}
            else None
        )
        if extracted is not None:
            cr_prompt = extracted
            cr_comment_id = cid
        writes.append(
            CachedCommentWrite(
                comment_node_id=cid,
                author_login=login,
                body_markdown=body,
                has_combined_agent_prompt=extracted is not None,
                created_at=str(item.get("createdAt") or fetched_at),
                updated_at=str(item.get("updatedAt") or fetched_at),
                fetched_at=fetched_at,
            )
        )
    return writes, cr_prompt, cr_comment_id


async def read_cached_repositories(
    store: RemoteCacheStore, workspace_id: str
) -> list[dict[str, object]]:
    """Return workspace-linked repositories with access status and open counts.

    Returns
    -------
    list[dict[str, object]]
        CamelCase JSON-ready repository descriptors ordered by repository slug.
    """
    async with store.engine.connect() as conn:
        rows = (
            await conn.execute(
                sa.text(
                    "SELECT r.repository, r.access_status, r.is_private, "
                    "r.default_branch, r.installation_id, "
                    "i.graphql_remaining, i.graphql_reset_at, "
                    "(SELECT count(*) FROM github_issues gi "
                    " WHERE gi.github_host = r.github_host "
                    "   AND gi.repository = r.repository "
                    "   AND gi.state = 'open') AS open_issue_count "
                    "FROM workspace_repositories w "
                    "JOIN github_repositories r "
                    "  ON r.github_host = w.github_host "
                    " AND r.repository = w.repository "
                    "LEFT JOIN github_app_installations i "
                    "  ON i.github_host = r.github_host "
                    " AND i.installation_id = r.installation_id "
                    "WHERE w.workspace_id = :ws "
                    "ORDER BY r.repository"
                ),
                {"ws": workspace_id},
            )
        ).mappings()
        return [
            {
                "repository": str(r["repository"]),
                "accessStatus": str(r["access_status"]),
                "isPrivate": bool(r["is_private"]),
                "defaultBranch": r["default_branch"],
                "openIssueCount": int(r["open_issue_count"]),
                "graphqlRemaining": r["graphql_remaining"],
                "graphqlResetAt": r["graphql_reset_at"],
            }
            for r in rows
        ]


@dc.dataclass(frozen=True, slots=True)
class IssueQueryFilters:
    """Optional in-memory filters applied to cached repository issues."""

    label: str | None = None
    query: str | None = None


def matches_issue_filters(
    issue: dict[str, object], filters: IssueQueryFilters | None
) -> bool:
    """Return whether one cached issue matches optional label and text filters.

    Returns
    -------
    bool
        ``True`` when the issue satisfies all supplied filters.
    """
    if filters is None:
        return True
    raw_labels = typ.cast("list[object]", issue["labels"])
    labels = [str(item).lower() for item in raw_labels]
    if filters.label and filters.label.strip().lower() not in labels:
        return False
    if filters.query:
        haystack = " ".join((
            f"#{issue['issueNumber']}",
            str(issue["title"]),
            str(issue["bodyMarkdown"]),
            " ".join(labels),
        )).lower()
        return filters.query.strip().lower() in haystack
    return True


async def read_cached_issue_detail(
    store: RemoteCacheStore, repository: str, issue_number: int
) -> dict[str, object] | None:
    """Return one cached issue with its comments and extracted CodeRabbit prompt.

    Returns
    -------
    dict[str, object] or None
        CamelCase JSON-ready issue detail payload, or ``None`` when absent.
    """
    repo_key = repository.lower()
    async with store.engine.connect() as conn:
        issue = (
            (
                await conn.execute(
                    sa.text(
                        "SELECT repository, issue_number, title, state, url, "
                        "author_login, milestone_title, labels_json, body_markdown, "
                        "is_body_truncated, comment_count, comments_synced_at, "
                        "coderabbit_prompt_markdown, roadmap_anchors_json, "
                        "created_at, updated_at "
                        "FROM github_issues "
                        "WHERE github_host = :host AND repository = :repo "
                        "  AND issue_number = :num"
                    ),
                    {
                        "host": DEFAULT_GITHUB_HOST,
                        "repo": repo_key,
                        "num": issue_number,
                    },
                )
            )
            .mappings()
            .first()
        )
        if issue is None:
            return None
        comments = [
            {
                "commentId": str(c["comment_node_id"]),
                "authorLogin": c["author_login"],
                "bodyMarkdown": str(c["body_markdown"]),
                "isBodyTruncated": bool(c["is_body_truncated"]),
                "hasCombinedAgentPrompt": bool(c["has_combined_agent_prompt"]),
                "createdAt": str(c["created_at"]),
                "updatedAt": str(c["updated_at"]),
            }
            for c in (
                await conn.execute(
                    sa.text(
                        "SELECT comment_node_id, author_login, body_markdown, "
                        "is_body_truncated, has_combined_agent_prompt, "
                        "created_at, updated_at "
                        "FROM github_issue_comments "
                        "WHERE github_host = :host AND repository = :repo "
                        "  AND issue_number = :num "
                        "ORDER BY created_at ASC"
                    ),
                    {
                        "host": DEFAULT_GITHUB_HOST,
                        "repo": repo_key,
                        "num": issue_number,
                    },
                )
            ).mappings()
        ]
    return {
        "repository": str(issue["repository"]),
        "issueNumber": int(issue["issue_number"]),
        "title": str(issue["title"]),
        "state": str(issue["state"]),
        "url": str(issue["url"]),
        "authorLogin": issue["author_login"],
        "milestoneTitle": issue["milestone_title"],
        "labels": json.loads(str(issue["labels_json"])),
        "bodyMarkdown": str(issue["body_markdown"]),
        "promptMarkdown": clean_issue_markdown(
            str(issue["body_markdown"]),
            combined_agent_prompt=issue["coderabbit_prompt_markdown"],
        ),
        "isBodyTruncated": bool(issue["is_body_truncated"]),
        "commentCount": int(issue["comment_count"]),
        "commentsSyncedAt": issue["comments_synced_at"],
        "coderabbitPromptMarkdown": issue["coderabbit_prompt_markdown"],
        "roadmapAnchors": json.loads(str(issue["roadmap_anchors_json"])),
        "createdAt": str(issue["created_at"]),
        "updatedAt": str(issue["updated_at"]),
        "comments": comments,
    }


async def record_graphql_quota(
    store: RemoteCacheStore, repository: str, quota: GitHubRateLimitSnapshot
) -> None:
    """Share remaining points with repositories on the same installation."""
    if quota.remaining is None:
        return
    async with store.engine.begin() as conn:
        await conn.execute(
            sa.text(
                "UPDATE github_app_installations SET graphql_remaining=:remaining, "
                "graphql_reset_at=:reset WHERE github_host=:host AND installation_id=("
                "SELECT installation_id FROM github_repositories "
                "WHERE github_host=:host AND repository=:repo)"
            ),
            {
                "remaining": quota.remaining,
                "reset": quota.reset_at,
                "repo": repository,
                "host": DEFAULT_GITHUB_HOST,
            },
        )
