"""Read cached GitHub issues and comments as typed records.

``studio_service`` calls ``list_cached_issues`` for the issue list and
``read_cached_issue_detail`` for one issue. Both take a ``RemoteCacheStore`` and
return ``IssueRecord`` or ``IssueDetailRecord`` values from
``ishiban/github_facts.py``, so the service never handles raw SQL rows. The
module only reads. Writes live in ``remote_cache_issue_queries.py``, and
``studio_payloads.py`` turns these records into responses, as ADR 0021 requires.
"""

import json
import typing as typ

import sqlalchemy as sa

from ishiban.github_facts import CommentRecord, IssueDetailRecord, IssueRecord
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST, RemoteCacheStore

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

_ISSUE_COLUMNS = (
    "SELECT repository, issue_number, title, state, url, "
    "author_login, milestone_title, labels_json, body_markdown, "
    "is_body_truncated, comment_count, comments_synced_at, "
    "coderabbit_prompt_markdown, roadmap_anchors_json, created_at, updated_at "
    "FROM github_issues WHERE github_host = :host "
)
_OPEN_ISSUES = sa.text(
    _ISSUE_COLUMNS + "AND state = 'open' "
    "AND (:repo IS NULL OR repository = lower(:repo)) "
    "ORDER BY updated_at DESC, issue_number DESC"
)
_ONE_ISSUE = sa.text(_ISSUE_COLUMNS + "AND repository = :repo AND issue_number = :num")
_COMMENTS = sa.text(
    "SELECT comment_node_id, author_login, body_markdown, "
    "is_body_truncated, has_combined_agent_prompt, created_at, updated_at "
    "FROM github_issue_comments "
    "WHERE github_host = :host AND repository = :repo "
    "AND issue_number = :num ORDER BY created_at ASC"
)


def _issue(row: sa.RowMapping) -> IssueRecord:
    """Convert one issue row, decoding its JSON columns.

    Returns
    -------
    IssueRecord
        The issue as last cached.
    """
    return IssueRecord(
        repository=str(row["repository"]),
        issue_number=int(row["issue_number"]),
        title=str(row["title"]),
        state=str(row["state"]),
        url=str(row["url"]),
        author_login=row["author_login"],
        milestone_title=row["milestone_title"],
        labels=tuple(json.loads(str(row["labels_json"]))),
        body_markdown=str(row["body_markdown"]),
        is_body_truncated=bool(row["is_body_truncated"]),
        comment_count=int(row["comment_count"]),
        comments_synced_at=row["comments_synced_at"],
        coderabbit_prompt_markdown=row["coderabbit_prompt_markdown"],
        roadmap_anchors=tuple(json.loads(str(row["roadmap_anchors_json"]))),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


async def list_cached_issues(
    store: RemoteCacheStore, *, repository: str | None = None
) -> list[IssueRecord]:
    """Return open cached issues, most recently updated first.

    Returns
    -------
    list[IssueRecord]
        Issues for one repository, or for every cached repository.
    """
    async with store.engine.connect() as conn:
        rows = await conn.execute(
            _OPEN_ISSUES, {"host": DEFAULT_GITHUB_HOST, "repo": repository}
        )
        return [_issue(row) for row in rows.mappings()]


async def _read_comments(
    conn: AsyncConnection, key: dict[str, object]
) -> tuple[CommentRecord, ...]:
    """Read ordered cached comments for one issue.

    Returns
    -------
    tuple[CommentRecord, ...]
        Comments in creation order.
    """
    return tuple(
        CommentRecord(
            comment_node_id=str(row["comment_node_id"]),
            author_login=row["author_login"],
            body_markdown=str(row["body_markdown"]),
            is_body_truncated=bool(row["is_body_truncated"]),
            has_combined_agent_prompt=bool(row["has_combined_agent_prompt"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
        for row in (await conn.execute(_COMMENTS, key)).mappings()
    )


async def read_cached_issue_detail(
    store: RemoteCacheStore, repository: str, issue_number: int
) -> IssueDetailRecord | None:
    """Return one cached issue and its comments from a single connection.

    Returns
    -------
    IssueDetailRecord or None
        The issue, or None when it is not cached.
    """
    key: dict[str, object] = {
        "host": DEFAULT_GITHUB_HOST,
        "repo": repository.lower(),
        "num": issue_number,
    }
    async with store.engine.connect() as conn:
        row = (await conn.execute(_ONE_ISSUE, key)).mappings().first()
        if row is None:
            return None
        return IssueDetailRecord(_issue(row), await _read_comments(conn, key))
