"""Verify GitHub App Studio sync, installation routing, ETags, and zero secrets."""

import typing as typ

import httpx2
import pytest
import sqlalchemy as sa
from diagnostic_assertions import assert_warning_contract
from studio_support import (
    LEAK_MARKER,
    altered_issue_transport,
    app_transport,
    studio_transport,
)
from test_github_pr_support import make_installation_payload

from ishiban.roadmap_resolution import RoadmapKey, RoadmapSource
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_issue_reads import read_cached_issue_detail
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_repositories import read_cached_repositories
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink
from ishiban.studio_payloads import (
    issue_detail_payload,
    issue_payload,
    repository_payload,
)

if typ.TYPE_CHECKING:
    import pathlib

_WS = "ws-1"
_NOW = "2026-12-11T21:00:00Z"


async def _repositories(cache: RemoteCacheStore) -> list[dict[str, object]]:
    """Read repositories as the browser receives them.

    Returns
    -------
    list[dict[str, object]]
        One descriptor per linked repository.
    """
    records = await read_cached_repositories(cache, _WS)
    return [repository_payload(record) for record in records]


@pytest.mark.asyncio
async def test_reconciles_all_and_selected_installations_and_not_installed(
    tmp_path: pathlib.Path,
) -> None:
    """GAP-006/VER-006: Reconciles 'all', 'selected', and uninstalled repos."""
    installs = [
        make_installation_payload(101, "leynos"),
        make_installation_payload(202, "df12", account_type="Organization")
        | {"repository_selection": "selected"},
    ]

    def _api(request: httpx2.Request) -> httpx2.Response:
        """Serve paginated selected-installation repositories.

        Returns
        -------
        httpx2.Response
            JSON repository page or HTTP 404.
        """
        if request.url.path == "/installation/repositories":
            return httpx2.Response(
                200,
                json={"repositories": [{"full_name": "df12/allowed"}]},
            )
        return httpx2.Response(404)

    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    transport = app_transport(installs, _api)
    try:
        await replace_workspace_repositories(
            cache,
            _WS,
            [
                CachedWorkspaceRepoLink("leynos/ishiban", 1, is_private=False),
                CachedWorkspaceRepoLink("df12/allowed", 2, is_private=True),
                CachedWorkspaceRepoLink("df12/excluded", 3, is_private=True),
                CachedWorkspaceRepoLink("uninstalled-org/tool", 4, is_private=False),
            ],
            _NOW,
        )
        sync = StudioGitHubSync(cache, transport)
        outcome = await sync.sync_installations(_WS)
        assert outcome.error_category is None, "Installation sync must succeed."
        await _publish_progress(cache)
        repos = await _repositories(cache)
        summaries = _progress_labels(repos)
        assert summaries["df12/allowed"] == "1/2 · 50%", "Exclude nested details."
        assert next(
            r["roadmapReady"] for r in repos if r["repository"] == "df12/allowed"
        ) == ["1.1.2"], "List ready task anchors."
        _assert_graph_access(repos)
        assert summaries["df12/excluded"] is None, "Do not reveal inaccessible totals."
        assert summaries["leynos/ishiban"] is None, "A cold cache has no progress."
        status_by_repo = {r["repository"]: r["accessStatus"] for r in repos}
        expected = {
            "df12/allowed": "accessible",
            "df12/excluded": "not_installed",
            "leynos/ishiban": "accessible",
            "uninstalled-org/tool": "not_installed",
        }
        assert status_by_repo == expected, "Distinguish installation scopes."
        await SharedPublications(cache, _NOW).save(
            RoadmapKey("leynos/ishiban", "commit", "hash"),
            RoadmapSource("roadmap.md", "blob", "text"),
        )
        labels = _progress_labels(await _repositories(cache))
        assert labels["leynos/ishiban"] == "Markdown only", "No export has no totals."
    finally:
        await transport.close()
        await cache.close()


@pytest.mark.asyncio
async def test_syncs_issues_etag_not_modified_comments_and_never_persists_secrets(
    tmp_path: pathlib.Path,
) -> None:
    """Sync GraphQL issues, 304 ETag, CodeRabbit comments, zero secrets."""
    calls: list[str] = []
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    transport = studio_transport(calls=calls)
    try:
        await replace_workspace_repositories(
            cache,
            _WS,
            [CachedWorkspaceRepoLink("leynos/ishiban", 1, is_private=False)],
            _NOW,
        )
        sync = StudioGitHubSync(cache, transport)
        await sync.sync_installations(_WS)
        first = await sync.sync_repository_issues("leynos/ishiban")
        assert first.freshness == "refreshed", "Cold sync must fetch GraphQL issues."
        second = await sync.sync_repository_issues("leynos/ishiban")
        assert second.freshness == "revalidated", (
            "Matching REST ETag 304 must revalidate without GraphQL refetch."
        )
        detail_outcome = await sync.sync_issue_detail("leynos/ishiban", 104)
        assert detail_outcome.error_category is None, "Detail sync must succeed."
        assert (await _repositories(cache))[0]["graphqlRemaining"] == 4567, (
            "Remember installation quota."
        )
        detail = await _detail(cache)
        assert detail["coderabbitPromptMarkdown"] == "Ship Studio step 1.", (
            "CodeRabbit combined prompt must be extracted and cached."
        )
        assert detail["roadmapAnchors"] == ["4.2.1"], (
            "Dotted GIST anchor must be stored on cached issue."
        )
        assert calls.count("/graphql") == 2, (
            "Expected 1 issue list + 1 detail GraphQL call."
        )

        wal_path = cache.db_path.with_name(f"{cache.db_path.name}-wal")
        raw_db_bytes = cache.db_path.read_bytes()
        if wal_path.exists():
            raw_db_bytes += wal_path.read_bytes()
        assert LEAK_MARKER.encode() not in raw_db_bytes, (
            "Installation access tokens must never enter remote-cache.sqlite3."
        )
        for marker in (b"BEGIN RSA", b"BEGIN PRIVATE KEY"):
            assert marker not in raw_db_bytes, (
                "Private key material must never enter remote-cache.sqlite3."
            )
    finally:
        await transport.close()
        await cache.close()


@pytest.mark.asyncio
async def test_body_plan_survives_detail_persistence_without_comment_provenance(
    tmp_path: pathlib.Path,
) -> None:
    """A body plan stays available while the comment-only cache field stays null."""
    body = (
        "Requirement.\n"
        "<details><summary>All AI agent prompts combined</summary>\n"
        "```text\nBody plan.\n```\n</details>"
    )
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    transport = altered_issue_transport({
        "body": body,
        "comments": {"totalCount": 0, "nodes": []},
    })
    try:
        await replace_workspace_repositories(
            cache,
            _WS,
            [CachedWorkspaceRepoLink("leynos/ishiban", 1, is_private=False)],
            _NOW,
        )
        sync = StudioGitHubSync(cache, transport)
        await sync.sync_installations(_WS)
        outcome = await sync.sync_issue_detail("leynos/ishiban", 104)
        assert outcome.freshness == "refreshed", "Persist a body-only plan."
        record = await read_cached_issue_detail(cache, "leynos/ishiban", 104)
        assert record is not None, "Keep the saved detail."
        assert record.issue.coderabbit_prompt_markdown is None, (
            "Do not label body text as a comment plan."
        )
        async with cache.engine.connect() as connection:
            provenance = await connection.scalar(
                sa.text(
                    "SELECT coderabbit_comment_id FROM github_issues "
                    "WHERE repository = :repo AND issue_number = :number"
                ),
                {"repo": "leynos/ishiban", "number": 104},
            )
        assert provenance is None, "Persist no invented comment identity."
        assert issue_payload(record.issue)["hasCoderabbitPrompt"] is True, (
            "The list advertises the same body plan as the detail view."
        )
        detail = issue_detail_payload(record)
        assert detail["coderabbitPromptMarkdown"] == "Body plan.", (
            "Expose the body plan to both Studio composers."
        )
        assert "Body plan." in str(detail["promptMarkdown"]), (
            "Keep the body plan in the composed prompt."
        )
    finally:
        await transport.close()
        await cache.close()


@pytest.mark.parametrize(
    ("start", "label"), [("2.1", "0/1 · 0%"), (2, "Markdown only")]
)
@pytest.mark.asyncio
async def test_an_unreadable_stored_export_is_logged_once(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    start: object,
    label: str,
) -> None:
    """Say why a picker entry lost its totals, without the export's text."""
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    transport = studio_transport(calls=[])
    try:
        await replace_workspace_repositories(
            cache,
            _WS,
            [CachedWorkspaceRepoLink("leynos/ishiban", 1, is_private=False)],
            _NOW,
        )
        await StudioGitHubSync(cache, transport).sync_installations(_WS)
        selector = {"project": "Weaver", "start": start}
        task = {"number": "1.1.1", "external_requires": [selector]}
        phase = {"number": "1", "steps": [{"number": "1.1", "tasks": [task]}]}
        await SharedPublications(cache, _NOW).save(
            RoadmapKey("leynos/ishiban", "commit", "hash"),
            RoadmapSource("roadmap.md", "blob", "text", {"phases": [phase]}),
        )
        labels = _progress_labels(await _repositories(cache))
    finally:
        await transport.close()
        await cache.close()
    assert labels == {"leynos/ishiban": label}, "Keep the repository in the picker."
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.studio_payloads",
                "Roadmap summary unavailable category=malformed_export",
            )
        ]
        * (not isinstance(start, str)),
        secrets=["Weaver", "leynos/ishiban", "1.1.1"],
    )


def _progress_labels(repos: list[dict[str, object]]) -> dict[object, object]:
    """Index each repository's picker label by its name.

    Returns
    -------
    dict
        For example, ``{"df12/allowed": "1/2 · 50%"}``.
    """
    return {r["repository"]: r["roadmapProgress"] for r in repos}


async def _detail(cache: RemoteCacheStore) -> dict[str, object]:
    """Read the synchronized issue as the browser receives it.

    Returns
    -------
    dict[str, object]
        The issue with its comments.
    """
    record = await read_cached_issue_detail(cache, "leynos/ishiban", 104)
    assert record is not None, "Synced issue detail must exist in cache."
    return issue_detail_payload(record)


def _assert_graph_access(repos: list[dict[str, object]]) -> None:
    """Verify the cache exports only graph evidence for accessible projects."""
    graphs = {r["repository"]: r.get("roadmapGraph") for r in repos}
    assert graphs["df12/allowed"] == {
        "tasks": [
            {
                "number": "1.1.1",
                "state": "done",
                "requires": [],
                "external_requires": [],
            },
            {
                "number": "1.1.2",
                "state": "open",
                "requires": [],
                "external_requires": [],
            },
        ],
        "groups": {"1": ["1.1.1", "1.1.2"], "1.1": ["1.1.1", "1.1.2"]},
    }, "Only unresolved edges and numbered tasks belong in the heatmap."
    assert graphs["df12/excluded"] is None, "Restricted graphs must stay private."


async def _publish_progress(cache: RemoteCacheStore) -> None:
    """Seed the same document for an accessible and a restricted project."""
    publications = SharedPublications(cache, _NOW)
    tasks = [
        {"number": "1.1.1", "state": "done", "details": [{"state": "open"}]},
        {"number": "1.1.2", "state": "open", "requires": ["1.1.1"]},
    ]
    source = RoadmapSource(
        "roadmap.md",
        "blob",
        "text",
        {
            "format_version": 4,
            "phases": [{"number": "1", "steps": [{"number": "1.1", "tasks": tasks}]}],
        },
    )
    for slug in ("df12/allowed", "df12/excluded"):
        await publications.save(RoadmapKey(slug, "commit", "hash"), source)
