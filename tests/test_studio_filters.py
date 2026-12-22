"""Check the label and text filters on the Studio issue list."""

import typing as typ

import pytest
from falcon import testing
from studio_support import cached_issue, linked_reader, studio_service

from ishiban.api import AppConfig, create_app
from ishiban.github_facts import (
    IssueFacts,
    IssueQueryFilters,
    IssueRecord,
    matches_issue_filters,
)
from ishiban.storage import Store
from ishiban.storage.remote_cache_queries import upsert_issues

if typ.TYPE_CHECKING:
    import pathlib

_WS = "ws-1"
_REPO = "leynos/ishiban"
_NOW = "2026-12-11T21:00:00Z"
_ISSUE = IssueRecord(
    repository=_REPO,
    issue_number=104,
    title="Surface roadmap",
    state="open",
    url=f"https://github.com/{_REPO}/issues/104",
    author_login=None,
    milestone_title=None,
    labels=("Roadmap", "ui"),
    body_markdown="Draw the Dependency graph.",
    is_body_truncated=False,
    comment_count=0,
    comments_synced_at=None,
    coderabbit_prompt_markdown=None,
    roadmap_anchors=(),
    created_at=_NOW,
    updated_at=_NOW,
)


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (None, True),
        (IssueQueryFilters(), True),
        (IssueQueryFilters(label=" roadmap "), True),
        (IssueQueryFilters(label="road"), False),
        (IssueQueryFilters(query="#104"), True),
        (IssueQueryFilters(query="#105"), False),
        (IssueQueryFilters(query="dependency GRAPH"), True),
        (IssueQueryFilters(label="ui", query="absent"), False),
        (IssueQueryFilters(label="absent", query="roadmap"), False),
    ],
)
def test_filters_match_labels_whole_and_text_anywhere(
    filters: IssueQueryFilters | None, *, expected: bool
) -> None:
    """Both filters ignore case, and both must hold."""
    assert matches_issue_filters(_ISSUE, filters) is expected, "Apply every filter."


def _second_issue() -> IssueFacts:
    """Describe an issue that differs from the fixture in label and body.

    Returns
    -------
    IssueFacts
        Open issue ready for the cache.
    """
    return IssueFacts(
        repository=_REPO,
        issue_number=108,
        node_id="I_108",
        title="Add prompts",
        state="open",
        url=f"https://github.com/{_REPO}/issues/108",
        body_markdown="Only this body mentions a heron.",
        comment_count=0,
        created_at=_NOW,
        updated_at=_NOW,
        fetched_at=_NOW,
        labels=("studio",),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", [104, 108]),
        ("&label=roadmap", [104]),
        ("&label=studio", [108]),
        ("&q=HERON", [108]),
        ("&q=absent", []),
    ],
)
async def test_issue_route_applies_its_filters(
    tmp_path: pathlib.Path, query: str, expected: list[int]
) -> None:
    """Each query parameter selects issues, and a miss selects none."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'observatory.sqlite3'}", _WS)
    await store.initialize()
    service = studio_service(tmp_path / "cache", linked_reader(_REPO))
    config = AppConfig(workspace_slug="leynos", studio_service=service)
    async with testing.ASGIConductor(create_app(store, config)) as client:
        await client.get(f"/api/v1/studio/issues?repo={_REPO}")
        await upsert_issues(service.cache, [cached_issue(_REPO)])
        reply = await client.get(f"/api/v1/studio/issues?repo={_REPO}{query}")
    found = sorted(row["issueNumber"] for row in reply.json["issues"])
    assert found == expected, "Filter the cached list by label and text."
