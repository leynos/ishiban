"""Bounded GitHub issue writes for the disposable Studio cache."""

import dataclasses as dc
import hashlib
import json
import typing as typ

import sqlalchemy as sa

from ishiban.storage.remote_cache import (
    DEFAULT_GITHUB_HOST,
    MAX_MARKDOWN_BYTES,
    RemoteCacheStore,
    SyncWatermark,
    truncate_utf8_bytes,
)
from ishiban.storage.remote_cache_watermarks import put_watermark

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection


@dc.dataclass(frozen=True, slots=True)
class CachedIssueWrite:
    """One GitHub issue row ready for bounded cache upsert."""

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
    github_host: str = DEFAULT_GITHUB_HOST


def _sha256_text(text: str) -> str:
    """Return hex SHA-256 digest for UTF-8 text.

    Returns
    -------
    str
        Lowercase hexadecimal digest.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_ISSUE_UPSERT = sa.text(
    "INSERT INTO github_issues ("
    "github_host, repository, issue_number, node_id, title, state, "
    "url, author_login, milestone_title, labels_json, body_markdown, "
    "body_sha256, is_body_truncated, "
    "comment_count, comments_synced_at, "
    "coderabbit_prompt_markdown, coderabbit_comment_id, "
    "roadmap_anchors_json, created_at, updated_at, fetched_at, "
    "last_accessed_at"
    ") VALUES ("
    ":host, :repo, :num, :nid, :title, :state, :url, :author, :ms, "
    ":labels, :body, :sha, :trunc, :cc, :csync, :cr_prompt, :cr_cid, "
    ":anchors, :created, :updated, :fetched, :fetched"
    ") ON CONFLICT(github_host, repository, "
    "issue_number) DO UPDATE SET "
    "node_id = excluded.node_id, title = excluded.title, "
    "state = excluded.state, url = excluded.url, "
    "author_login = excluded.author_login, "
    "milestone_title = excluded.milestone_title, "
    "labels_json = excluded.labels_json, "
    "body_markdown = excluded.body_markdown, "
    "body_sha256 = excluded.body_sha256, "
    "is_body_truncated = excluded.is_body_truncated, "
    "comment_count = excluded.comment_count, "
    "comments_synced_at = COALESCE(excluded.comments_synced_at, "
    "comments_synced_at), "
    "coderabbit_prompt_markdown = CASE "
    "WHEN excluded.comments_synced_at IS NULL THEN "
    "coderabbit_prompt_markdown ELSE "
    "excluded.coderabbit_prompt_markdown END, "
    "coderabbit_comment_id = CASE WHEN "
    "excluded.comments_synced_at IS NULL THEN "
    "coderabbit_comment_id ELSE "
    "excluded.coderabbit_comment_id END, "
    "roadmap_anchors_json = excluded.roadmap_anchors_json, "
    "updated_at = excluded.updated_at, "
    "fetched_at = excluded.fetched_at, "
    "last_accessed_at = excluded.last_accessed_at"
)


# Purged rows must take their ETags with them, or a later 304 revalidates nothing.
FORGET_ISSUE_SYNC = sa.text(
    "DELETE FROM sync_watermarks WHERE "
    "(resource_kind = 'github_issues_list' AND scope_key = :repo) OR "
    "(resource_kind = 'github_issue_comments' "
    "AND substr(scope_key, 1, length(:repo) + 1) = :repo || '#')"
)


# Proven access answers a refusal. Rate limits and other failures still wait.
FORGET_REFUSED_SYNC = sa.text(
    "DELETE FROM sync_watermarks WHERE last_error_category = 'not_installed' AND "
    "((resource_kind = 'github_issues_list' AND scope_key = :repo) OR "
    "(resource_kind = 'github_issue_comments' "
    "AND substr(scope_key, 1, length(:repo) + 1) = :repo || '#'))"
)


async def forget_repository(conn: AsyncConnection, repository: str) -> int:
    """Delete one repository's cached text and sync state after access ends.

    Returns
    -------
    int
        Number of rows of text deleted.
    """
    key = {"host": DEFAULT_GITHUB_HOST, "repo": repository}
    deleted = await conn.execute(
        sa.text(
            "DELETE FROM github_issues WHERE github_host = :host AND repository = :repo"
        ),
        key,
    )
    await conn.execute(FORGET_ISSUE_SYNC, {"repo": repository})
    return int(deleted.rowcount or 0)


async def prune_lru_issues(store: RemoteCacheStore) -> int:
    """Evict oldest ``last_accessed_at`` issues and clear affected list watermarks.

    Returns
    -------
    int
        Number of evicted issue rows.
    """
    async with store.engine.begin() as conn:
        evicted_repos = (
            (
                await conn.execute(
                    sa.text(
                        "SELECT DISTINCT repository FROM github_issues "
                        "WHERE rowid IN ("
                        "  SELECT rowid FROM github_issues "
                        "  ORDER BY last_accessed_at DESC, rowid DESC "
                        "  LIMIT -1 OFFSET :cap"
                        ")"
                    ),
                    {"cap": store.max_cached_issues},
                )
            )
            .scalars()
            .all()
        )
        result = await conn.execute(
            sa.text(
                "DELETE FROM github_issues "
                "WHERE rowid IN ("
                "  SELECT rowid FROM github_issues "
                "  ORDER BY last_accessed_at DESC, rowid DESC "
                "  LIMIT -1 OFFSET :cap"
                ")"
            ),
            {"cap": store.max_cached_issues},
        )
        for repo in evicted_repos:
            await conn.execute(
                sa.text(
                    "DELETE FROM sync_watermarks "
                    "WHERE resource_kind = 'github_issues_list' "
                    "AND scope_key = :repo"
                ),
                {"repo": str(repo).lower()},
            )
        return int(result.rowcount or 0)


async def _may_cache(conn: AsyncConnection, repository: str) -> bool:
    """Check the last proven access to a repository, for example ``a/b``.

    Returns
    -------
    bool
        False only for a private repository without proven access.
    """
    result = await conn.execute(
        sa.text(
            "SELECT is_private, access_status FROM github_repositories "
            "WHERE github_host=:host AND repository=:repo"
        ),
        {"host": DEFAULT_GITHUB_HOST, "repo": repository.lower()},
    )
    row = result.mappings().first()
    is_private = row is not None and bool(row["is_private"])
    return not is_private or str(row["access_status"]) == "accessible"


async def _drop_missing_open(
    conn: AsyncConnection, repository: str, issues: cabc.Sequence[CachedIssueWrite]
) -> None:
    """Delete open issues that the latest complete listing no longer contains."""
    await conn.execute(
        sa.text(
            "DELETE FROM github_issues WHERE github_host=:host "
            "AND repository=:repo "
            "AND state='open' AND issue_number NOT IN "
            "(SELECT value FROM json_each(:ids))"
        ),
        {
            "host": DEFAULT_GITHUB_HOST,
            "repo": repository,
            "ids": json.dumps([item.issue_number for item in issues]),
        },
    )


def _issue_values(item: CachedIssueWrite) -> dict[str, object]:
    """Bound one issue body and name its SQL parameters.

    Returns
    -------
    dict[str, object]
        Named parameters for the issue upsert.
    """
    body, is_truncated = truncate_utf8_bytes(
        item.body_markdown, max_bytes=MAX_MARKDOWN_BYTES
    )
    return {
        "host": item.github_host,
        "repo": item.repository.lower(),
        "num": item.issue_number,
        "nid": item.node_id,
        "title": item.title,
        "state": item.state,
        "url": item.url,
        "author": item.author_login,
        "ms": item.milestone_title,
        "labels": json.dumps(list(item.labels)),
        "body": body,
        "sha": _sha256_text(body),
        "trunc": 1 if is_truncated else 0,
        "cc": item.comment_count,
        "csync": item.comments_synced_at,
        "cr_prompt": item.coderabbit_prompt_markdown,
        "cr_cid": item.coderabbit_comment_id,
        "anchors": json.dumps(list(item.roadmap_anchors)),
        "created": item.created_at,
        "updated": item.updated_at,
        "fetched": item.fetched_at,
    }


async def write_proven_issue(conn: AsyncConnection, item: CachedIssueWrite) -> bool:
    """Write one issue in the transaction that checks access to its repository.

    Returns
    -------
    bool
        ``False``, with nothing written, for a private repository without
        proven access.
    """
    if not await _may_cache(conn, item.repository):
        return False
    await conn.execute(_ISSUE_UPSERT, _issue_values(item))
    return True


async def upsert_issues(
    store: RemoteCacheStore,
    issues: cabc.Sequence[CachedIssueWrite],
    *,
    replace_open_for: str | None = None,
    watermark: SyncWatermark | None = None,
) -> bool:
    """Insert or update cached issues, truncating oversized bodies and pruning LRU.

    ``watermark`` commits with the issues, so a later purge removes both.

    Returns
    -------
    bool
        ``False``, with nothing written, when any of the issues belongs to a
        private repository without proven access. The caller must not record a
        successful sync.
    """
    async with store.engine.begin() as conn:
        repositories = {item.repository for item in issues}
        if replace_open_for:
            repositories.add(replace_open_for)
        for repository in sorted(repositories):
            if not await _may_cache(conn, repository):
                return False
        if replace_open_for:
            await _drop_missing_open(conn, replace_open_for, issues)
        for item in issues:
            await conn.execute(_ISSUE_UPSERT, _issue_values(item))
        if watermark is not None:
            await put_watermark(conn, watermark)
    await store.prune_lru_issues()
    return True
