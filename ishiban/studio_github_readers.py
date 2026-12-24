"""GraphQL issue decoders and cache readers for Ishiban Issue Studio."""

import dataclasses as dc
import json
import logging
import typing as typ

import sqlalchemy as sa

from ishiban.issue_prompt import (
    extract_combined_agent_prompt,
    extract_roadmap_anchors,
)
from ishiban.repository_access import RepositoryStatus
from ishiban.roadmap_picker import decode_publication, picker_fields
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST, RemoteCacheStore
from ishiban.storage.remote_cache_queries import CachedCommentWrite, CachedIssueWrite
from ishiban.studio_github_detail import (
    read_cached_issue_detail as read_cached_issue_detail,
)

if typ.TYPE_CHECKING:
    from ishiban.github_app_auth import InstallationInfo
    from ishiban.github_app_http import GitHubRateLimitSnapshot

LOGGER = logging.getLogger(__name__)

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


def is_absent_issue(body: bytes) -> bool:
    """Tell a repository without the issue from any other GraphQL error.

    GitHub answers a missing issue, or a pull request's number, with HTTP 200
    and one ``NOT_FOUND`` error at the issue. The same error at the repository
    can mean lost access, so it stays a failure.

    Returns
    -------
    bool
        True only when the issue itself was not found.
    """
    payload = json.loads(body)
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list) or len(errors) != 1:
        return False
    error = errors[0]
    return isinstance(error, dict) and (error.get("type"), error.get("path")) == (
        "NOT_FOUND",
        ["repository", "issue"],
    )


def _field(value: object, key: str) -> str | None:
    """Read a nullable nested string such as an author's login.

    Returns
    -------
    str or None
        Field text when present.
    """
    return str(value.get(key)) if isinstance(value, dict) and value.get(key) else None


def _issue_labels(node: dict[str, object]) -> tuple[str, ...]:
    """Extract non-null label names from the bounded GraphQL issue node.

    Returns
    -------
    tuple[str, ...]
        Label names in upstream order.
    """
    labels_obj = node.get("labels")
    label_nodes = labels_obj.get("nodes") if isinstance(labels_obj, dict) else []
    return tuple(
        str(item.get("name"))
        for item in (label_nodes if isinstance(label_nodes, list) else [])
        if isinstance(item, dict) and item.get("name") is not None
    )


def _issue_comment_count(node: dict[str, object]) -> int:
    """Return a non-negative count from the nullable GraphQL comments object.

    Returns
    -------
    int
        The validated count, or zero when the field is absent.
    """
    comments_obj = node.get("comments")
    if isinstance(comments_obj, dict):
        count = comments_obj.get("totalCount")
        if isinstance(count, int) and not isinstance(count, bool):
            return max(0, count)
    return 0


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
    labels = _issue_labels(node)
    total_comments = _issue_comment_count(node)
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
            _comment_write(typ.cast("dict[str, object]", item), extracted, fetched_at)
        )
    return writes, cr_prompt, cr_comment_id


def _comment_write(
    item: dict[str, object],
    extracted: str | None,
    fetched_at: str,
) -> CachedCommentWrite:
    """Project one validated GraphQL comment to its bounded cache row.

    Returns
    -------
    CachedCommentWrite
        The bounded comment cache row.
    """
    return CachedCommentWrite(
        comment_node_id=str(item.get("id")),
        author_login=_field(item.get("author"), "login"),
        body_markdown=str(item.get("body") or ""),
        has_combined_agent_prompt=extracted is not None,
        created_at=str(item.get("createdAt") or fetched_at),
        updated_at=str(item.get("updatedAt") or fetched_at),
        fetched_at=fetched_at,
    )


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


async def read_cached_repositories(
    store: RemoteCacheStore, workspace_id: str, *, summaries: bool = True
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
                    "CASE WHEN m.repository IS NULL THEN NULL "
                    "WHEN m.file_path IS NULL THEN 'Unavailable' "
                    "ELSE 'Markdown only' END AS fallback, "
                    "CASE WHEN :summaries THEN m.export_json END AS roadmap_json, "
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
                    "LEFT JOIN roadmap_exports m ON m.github_host = r.github_host "
                    " AND m.repository = r.repository "
                    # An empty commit marks a retired document, not an absence.
                    " AND m.commit_oid <> '' "
                    " AND r.access_status = 'accessible' "
                    "WHERE w.workspace_id = :ws "
                    "ORDER BY r.repository"
                ),
                {"ws": workspace_id, "summaries": summaries},
            )
        ).mappings()
        return [
            {
                "repository": str(r["repository"]),
                "accessStatus": str(r["access_status"]),
                "isPrivate": bool(r["is_private"]),
                "defaultBranch": r["default_branch"],
                "openIssueCount": int(r["open_issue_count"]),
                **_stored_picker_fields(r["roadmap_json"], r["fallback"]),
                "graphqlRemaining": r["graphql_remaining"],
                "graphqlResetAt": r["graphql_reset_at"],
            }
            for r in rows
        ]


async def repository_statuses(
    store: RemoteCacheStore, workspace_id: str
) -> dict[str, RepositoryStatus]:
    """Read the access status of each linked repository.

    Returns
    -------
    dict[str, RepositoryStatus]
        For example, ``{"leynos/ishiban": RepositoryStatus.ACCESSIBLE}``.
    """
    rows = await read_cached_repositories(store, workspace_id, summaries=False)
    return {
        str(row["repository"]): RepositoryStatus(row["accessStatus"]) for row in rows
    }


@dc.dataclass(frozen=True, slots=True)
class IssueQueryFilters:
    """Optional in-memory filters applied to cached repository issues."""

    label: str | None = None
    query: str | None = None


def _issue_search_text(issue: dict[str, object], labels: list[str]) -> str:
    """Build the normalized search surface from one cached issue projection.

    Returns
    -------
    str
        Lowercase issue text and labels for local filtering.
    """
    return " ".join((
        f"#{issue['issueNumber']}",
        str(issue["title"]),
        str(issue["bodyMarkdown"]),
        " ".join(labels),
    )).lower()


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
        return filters.query.strip().lower() in _issue_search_text(issue, labels)
    return True


async def record_graphql_quota(
    store: RemoteCacheStore, repository: str, quota: GitHubRateLimitSnapshot
) -> None:
    """Share remaining points with repositories on the same installation."""
    if quota.remaining is None:
        return
    async with store.write() as conn:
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
