"""Read one cached Studio issue detail with comments and prompt text."""

import json
import typing as typ

import sqlalchemy as sa

from ishiban.issue_prompt import clean_issue_markdown
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST, RemoteCacheStore

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection


async def _read_comments(
    conn: AsyncConnection, repository: str, issue_number: int
) -> list[dict[str, object]]:
    """Read ordered cached comments for one issue.

    Returns
    -------
    list[dict[str, object]]
        JSON-ready comment payloads in creation order.
    """
    return [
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
                    "repo": repository,
                    "num": issue_number,
                },
            )
        ).mappings()
    ]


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
        comments = await _read_comments(conn, repo_key, issue_number)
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
