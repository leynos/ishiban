"""GraphQL issue queries and decoders for Ishiban Issue Studio.

Decoding returns plain facts. The remote cache decides how to store them.
"""

import json
import typing as typ

from ishiban import issue_prompt
from ishiban.github_facts import CommentFacts, IssueFacts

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


def _nodes(parent: dict[str, object], connection: str) -> list[dict[str, object]]:
    """Read a GraphQL connection's nodes, skipping anything that is not an object.

    Returns
    -------
    list[dict[str, object]]
        For example, the label objects under ``labels``.
    """
    holder = parent.get(connection)
    nodes = holder.get("nodes") if isinstance(holder, dict) else None
    if not isinstance(nodes, list):
        return []
    return [
        typ.cast("dict[str, object]", item) for item in nodes if isinstance(item, dict)
    ]


def _issue_labels(node: dict[str, object]) -> tuple[str, ...]:
    """Extract non-null label names from the bounded GraphQL issue node.

    Returns
    -------
    tuple[str, ...]
        Label names in upstream order.
    """
    return tuple(
        str(item["name"])
        for item in _nodes(node, "labels")
        if item.get("name") is not None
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
) -> IssueFacts:
    """Convert one GraphQL ``Issue`` JSON object into :class:`IssueFacts`.

    Returns
    -------
    IssueFacts
        Normalized issue facts.
    """
    title = str(node.get("title") or "")
    body = str(node.get("body") or "")
    labels = _issue_labels(node)
    total_comments = _issue_comment_count(node)
    state = "closed" if node.get("state") == "CLOSED" else "open"
    number_val = node.get("number")
    issue_number = number_val if isinstance(number_val, int) else 0
    return IssueFacts(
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
        roadmap_anchors=issue_prompt.extract_roadmap_anchors(title, body),
    )


def decode_graphql_comments(
    issue_node: dict[str, object], fetched_at: str
) -> tuple[list[CommentFacts], str | None, str | None]:
    """Decode GraphQL comments and return the newest CodeRabbit combined prompt.

    Returns
    -------
    tuple[list[CommentFacts], str | None, str | None]
        Comment facts, extracted combined prompt, and its comment node ID.
    """
    writes: list[CommentFacts] = []
    cr_prompt: str | None = None
    cr_comment_id: str | None = None
    for item in _nodes(issue_node, "comments"):
        if not item.get("id"):
            continue
        cid = str(item.get("id"))
        body = str(item.get("body") or "")
        login = _field(item.get("author"), "login")
        extracted = (
            issue_prompt.extract_combined_agent_prompt(body)
            if login in {"coderabbitai", "coderabbitai[bot]"}
            else None
        )
        if extracted is not None:
            cr_prompt = extracted
            cr_comment_id = cid
        writes.append(_comment_facts(item, extracted, fetched_at))
    return writes, cr_prompt, cr_comment_id


def choose_issue_agent_prompt(
    issue_node: dict[str, object], comment_prompt: str | None
) -> str | None:
    """Prefer the latest separate plan, falling back to the issue's own block.

    Returns
    -------
    str or None
        One combined plan, or None when neither source supplies one.
    """
    if comment_prompt is not None:
        return comment_prompt
    body = issue_node.get("body")
    return issue_prompt.extract_combined_agent_prompt(
        body if isinstance(body, str) else ""
    )


def _comment_facts(
    item: dict[str, object],
    extracted: str | None,
    fetched_at: str,
) -> CommentFacts:
    """Project one validated GraphQL comment to plain facts.

    Returns
    -------
    CommentFacts
        The decoded comment.
    """
    return CommentFacts(
        comment_node_id=str(item.get("id")),
        author_login=_field(item.get("author"), "login"),
        body_markdown=str(item.get("body") or ""),
        has_combined_agent_prompt=extracted is not None,
        created_at=str(item.get("createdAt") or fetched_at),
        updated_at=str(item.get("updatedAt") or fetched_at),
        fetched_at=fetched_at,
    )
