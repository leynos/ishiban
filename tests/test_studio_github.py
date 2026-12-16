"""Verify GitHub App Studio sync, installation routing, ETags, and zero secrets."""

import typing as typ

import httpx2
import pytest
from studio_support import studio_transport
from test_github_pr_support import (
    TEST_RSA_KEY,
    make_github_app_mock_transport,
    make_installation_payload,
)

from ishiban.github_app_config import GitHubAppConfig
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.roadmap_resolution import RoadmapKey, RoadmapSource
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_github import (
    StudioGitHubSync,
    read_cached_issue_detail,
    read_cached_repositories,
)
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_WS = "ws-1"
_NOW = "2026-12-11T21:00:00Z"


def _make_transport(
    installations: list[dict[str, object]],
    api_handler: cabc.Callable[[httpx2.Request], httpx2.Response],
    *,
    app_id: int = 6169224,
) -> GitHubAppTransport:
    """Create one mocked ``GitHubAppTransport`` for Studio sync tests.

    Returns
    -------
    GitHubAppTransport
        In-process mocked HTTPS GitHub App transport.
    """
    return GitHubAppTransport(
        GitHubAppConfig(app_id=app_id),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            installations,
            token_factory=lambda install_id: f"ghs_secret_token_{install_id}",
            api_handler=api_handler,
        ),
    )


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
    transport = _make_transport(installs, _api)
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
        repos = await read_cached_repositories(cache, _WS)
        summaries = {r["repository"]: r["roadmapProgress"] for r in repos}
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
        labels = {
            r["repository"]: r["roadmapProgress"]
            for r in await read_cached_repositories(cache, _WS)
        }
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
        assert (await read_cached_repositories(cache, _WS))[0][
            "graphqlRemaining"
        ] == 4567, "Remember installation quota."
        detail = await read_cached_issue_detail(cache, "leynos/ishiban", 104)
        assert detail is not None, "Synced issue detail must exist in cache."
        assert detail["coderabbitPromptMarkdown"] == "Ship Studio step 1.", (
            "CodeRabbit combined prompt must be extracted and cached."
        )
        assert detail["roadmapAnchors"] == ["4.2.1"], (
            "Dotted GIST anchor must be stored on cached issue."
        )
        assert calls.count("/graphql") == 2, (
            "Expected 1 issue list + 1 detail GraphQL call."
        )

        raw_db_bytes = cache.db_path.read_bytes()
        assert b"ghs_bdd_secret_" not in raw_db_bytes, (
            "Installation access tokens must never enter remote-cache.sqlite3."
        )
        assert b"BEGIN RSA" not in raw_db_bytes, (
            "Private key material must never enter remote-cache.sqlite3."
        )
    finally:
        await transport.close()
        await cache.close()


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
