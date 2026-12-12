"""Typed read/write query helpers over :class:`RemoteCacheStore`."""

import dataclasses as dc
import hashlib
import json
import typing as typ

import sqlalchemy as sa

from ishiban.storage.remote_cache import (
    DEFAULT_GITHUB_HOST,
    MAX_COMMENTS_PER_ISSUE,
    MAX_MARKDOWN_BYTES,
    RemoteCacheStore,
    truncate_utf8_bytes,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@dc.dataclass(frozen=True, slots=True)
class CachedInstallationWrite:
    """One non-secret GitHub App installation record ready for cache upsert."""

    installation_id: int
    app_id: int
    account_login: str
    account_type: str
    repository_selection: str
    fetched_at: str
    is_suspended: bool = False
    permissions_json: str = "{}"
    rest_remaining: int | None = None
    rest_reset_at: str | None = None
    graphql_remaining: int | None = None
    graphql_reset_at: str | None = None
    github_host: str = DEFAULT_GITHUB_HOST


@dc.dataclass(frozen=True, slots=True)
class CachedRepositoryWrite:
    """One normalized repository row ready for cache upsert."""

    repository: str
    fetched_at: str
    access_status: str = "unknown"
    installation_id: int | None = None
    is_private: bool = False
    github_repo_id: int | None = None
    default_branch: str | None = None
    github_host: str = DEFAULT_GITHUB_HOST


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


@dc.dataclass(frozen=True, slots=True)
class CachedCommentWrite:
    """One GitHub issue comment row ready for bounded cache replacement."""

    comment_node_id: str
    author_login: str | None
    body_markdown: str
    has_combined_agent_prompt: bool
    created_at: str
    updated_at: str
    fetched_at: str


def _sha256_text(text: str) -> str:
    """Return hex SHA-256 digest for UTF-8 text.

    Returns
    -------
    str
        Lowercase hexadecimal digest.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def upsert_installation(
    store: RemoteCacheStore, item: CachedInstallationWrite
) -> None:
    """Insert or update one non-secret ``github_app_installations`` row."""
    async with store.engine.begin() as conn:
        await conn.execute(
            sa.text(
                "INSERT INTO github_app_installations ("
                "github_host, installation_id, app_id, account_login, account_type, "
                "repository_selection, permissions_json, is_suspended, rest_remaining, "
                "rest_reset_at, graphql_remaining, graphql_reset_at, fetched_at"
                ") VALUES ("
                ":host, :iid, :aid, :login, :atype, :sel, :perms, :susp, "
                ":rest_rem, :rest_rst, :gql_rem, :gql_rst, :fetched"
                ") ON CONFLICT(github_host, installation_id) DO UPDATE SET "
                "app_id = excluded.app_id, account_login = excluded.account_login, "
                "account_type = excluded.account_type, "
                "repository_selection = excluded.repository_selection, "
                "permissions_json = excluded.permissions_json, "
                "is_suspended = excluded.is_suspended, "
                "rest_remaining = COALESCE(excluded.rest_remaining, rest_remaining), "
                "rest_reset_at = COALESCE(excluded.rest_reset_at, rest_reset_at), "
                "graphql_remaining = COALESCE(excluded.graphql_remaining, "
                "graphql_remaining), "
                "graphql_reset_at = COALESCE(excluded.graphql_reset_at, "
                "graphql_reset_at), "
                "fetched_at = excluded.fetched_at"
            ),
            {
                "host": item.github_host,
                "iid": item.installation_id,
                "aid": item.app_id,
                "login": item.account_login.lower(),
                "atype": item.account_type,
                "sel": item.repository_selection,
                "perms": item.permissions_json,
                "susp": 1 if item.is_suspended else 0,
                "rest_rem": item.rest_remaining,
                "rest_rst": item.rest_reset_at,
                "gql_rem": item.graphql_remaining,
                "gql_rst": item.graphql_reset_at,
                "fetched": item.fetched_at,
            },
        )


async def upsert_repository(
    store: RemoteCacheStore, item: CachedRepositoryWrite
) -> None:
    """Insert or update one normalized ``github_repositories`` row."""
    repo_key = item.repository.lower()
    async with store.engine.begin() as conn:
        await conn.execute(
            sa.text(
                "INSERT INTO github_repositories ("
                "github_host, repository, github_repo_id, installation_id, "
                "access_status, default_branch, "
                "is_private, fetched_at, last_accessed_at"
                ") VALUES ("
                ":host, :repo, :rid, :iid, :status, :branch, :priv, :fetched, :fetched"
                ") ON CONFLICT(github_host, repository) DO UPDATE SET "
                "github_repo_id = COALESCE(excluded.github_repo_id, github_repo_id), "
                "installation_id = excluded.installation_id, "
                "access_status = excluded.access_status, "
                "default_branch = COALESCE(excluded.default_branch, default_branch), "
                "is_private = excluded.is_private, "
                "fetched_at = excluded.fetched_at, "
                "last_accessed_at = excluded.last_accessed_at"
            ),
            {
                "host": item.github_host,
                "repo": repo_key,
                "rid": item.github_repo_id,
                "iid": item.installation_id,
                "status": item.access_status,
                "branch": item.default_branch,
                "priv": 1 if item.is_private else 0,
                "fetched": item.fetched_at,
            },
        )


async def upsert_issues(
    store: RemoteCacheStore,
    issues: cabc.Sequence[CachedIssueWrite],
    *,
    replace_open_for: str | None = None,
) -> None:
    """Insert or update cached issues, truncating oversized bodies and pruning LRU."""
    async with store.engine.begin() as conn:
        if replace_open_for:
            await conn.execute(
                sa.text(
                    "DELETE FROM github_issues WHERE github_host=:host "
                    "AND repository=:repo "
                    "AND state='open' AND issue_number NOT IN "
                    "(SELECT value FROM json_each(:ids))"
                ),
                {
                    "host": DEFAULT_GITHUB_HOST,
                    "repo": replace_open_for,
                    "ids": json.dumps([item.issue_number for item in issues]),
                },
            )
        for item in issues:
            body, is_truncated = truncate_utf8_bytes(
                item.body_markdown, max_bytes=MAX_MARKDOWN_BYTES
            )
            await conn.execute(
                sa.text(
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
                ),
                {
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
                },
            )
    await store.prune_lru_issues()


async def replace_issue_comments(
    store: RemoteCacheStore,
    repository: str,
    issue_number: int,
    comments: cabc.Sequence[CachedCommentWrite],
) -> None:
    """Replace up to ``MAX_COMMENTS_PER_ISSUE`` cached comments for one issue."""
    repo_key = repository.lower()
    bounded = comments[-MAX_COMMENTS_PER_ISSUE:]
    async with store.engine.begin() as conn:
        await conn.execute(
            sa.text(
                "DELETE FROM github_issue_comments "
                "WHERE github_host = :host AND repository = :repo "
                "AND issue_number = :num"
            ),
            {"host": DEFAULT_GITHUB_HOST, "repo": repo_key, "num": issue_number},
        )
        for item in bounded:
            body, is_truncated = truncate_utf8_bytes(
                item.body_markdown, max_bytes=MAX_MARKDOWN_BYTES
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO github_issue_comments ("
                    "github_host, comment_node_id, repository, issue_number, "
                    "author_login, body_markdown, is_body_truncated, "
                    "has_combined_agent_prompt, created_at, updated_at, fetched_at"
                    ") VALUES ("
                    ":host, :cid, :repo, :num, :author, :body, :trunc, :has_cr, "
                    ":created, :updated, :fetched"
                    ")"
                ),
                {
                    "host": DEFAULT_GITHUB_HOST,
                    "cid": item.comment_node_id,
                    "repo": repo_key,
                    "num": issue_number,
                    "author": item.author_login,
                    "body": body,
                    "trunc": 1 if is_truncated else 0,
                    "has_cr": 1 if item.has_combined_agent_prompt else 0,
                    "created": item.created_at,
                    "updated": item.updated_at,
                    "fetched": item.fetched_at,
                },
            )


async def touch_issue_access(
    store: RemoteCacheStore,
    repository: str,
    issue_number: int,
    accessed_at: str,
) -> None:
    """Update ``last_accessed_at`` for one cached issue when read."""
    async with store.engine.begin() as conn:
        await conn.execute(
            sa.text(
                "UPDATE github_issues SET last_accessed_at = :ts "
                "WHERE github_host = :host AND repository = :repo "
                "AND issue_number = :num"
            ),
            {
                "ts": accessed_at,
                "host": DEFAULT_GITHUB_HOST,
                "repo": repository.lower(),
                "num": issue_number,
            },
        )


async def list_cached_issues(
    store: RemoteCacheStore,
    *,
    repository: str | None = None,
    state: str = "open",
    github_host: str = DEFAULT_GITHUB_HOST,
) -> list[dict[str, object]]:
    """Return cached issues ordered by ``updated_at DESC``.

    Returns
    -------
    list[dict[str, object]]
        CamelCase JSON-ready issue summary dictionaries.
    """
    params = {"host": github_host, "state": state, "repo": repository}
    async with store.engine.connect() as conn:
        rows = (
            await conn.execute(
                sa.text(
                    "SELECT repository, issue_number, title, state, url, "
                    "author_login, milestone_title, labels_json, comment_count, "
                    "coderabbit_prompt_markdown, roadmap_anchors_json, "
                    "created_at, updated_at, is_body_truncated, body_markdown "
                    "FROM github_issues WHERE github_host = :host AND state = :state "
                    "AND (:repo IS NULL OR repository = lower(:repo)) "
                    "ORDER BY updated_at DESC, issue_number DESC"
                ),
                params,
            )
        ).mappings()
        return [
            {
                "repository": str(row["repository"]),
                "issueNumber": int(row["issue_number"]),
                "title": str(row["title"]),
                "state": str(row["state"]),
                "url": str(row["url"]),
                "authorLogin": row["author_login"],
                "milestoneTitle": row["milestone_title"],
                "labels": json.loads(str(row["labels_json"])),
                "commentCount": int(row["comment_count"]),
                "hasCoderabbitPrompt": row["coderabbit_prompt_markdown"] is not None,
                "roadmapAnchors": json.loads(str(row["roadmap_anchors_json"])),
                "createdAt": str(row["created_at"]),
                "updatedAt": str(row["updated_at"]),
                "isBodyTruncated": bool(row["is_body_truncated"]),
                "bodyMarkdown": str(row["body_markdown"]),
            }
            for row in rows
        ]
