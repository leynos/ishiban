"""Verify CodeRabbit review detection, collector projection, and dashboard dump."""

import json
import typing as typ

import pytest
from test_pull_requests import RecordingStore

from ishiban.collector import Collector
from ishiban.collector_enrichment import EnrichmentCaches
from ishiban.collector_wiring import CollectorOptions
from ishiban.dashboard_dump import build_dashboard_dump
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import CatalogueEntry, PullRequest, PullRequestStackFacts
from ishiban.github_pr import PullRequestLookupResult, read_pull_requests
from ishiban.github_reviews import (
    GitHubActor,
    GitHubCommit,
    GitHubReview,
    GitHubReviewConnection,
    has_unpushed_coderabbit_review,
)
from ishiban.observation import CataloguePage, DiscoveredSession, PullRequestSummary
from ishiban.primary_pr import classify_primary_pr_coderabbit_review
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

PR_ONE = "https://github.com/example/project/pull/101"
PR_TWO = "https://github.com/example/project/pull/102"


def test_failed_refresh_after_push_invalidates_review_but_keeps_workflow() -> None:
    """An unavailable new head cannot keep a cached review claim current."""
    caches = EnrichmentCaches()
    caches.pr_cache[PR_ONE] = PullRequest(
        url=PR_ONE,
        status="open",
        title="Reviewed before the push",
        base_ref_name="main",
        default_branch_name="main",
        has_coderabbit_review=True,
    )

    caches.remember(
        PullRequestLookupResult(records={}, is_partial=True, failure="http"),
        DefaultBranchCache(),
    )

    cached = caches.pr_cache[PR_ONE]
    assert cached.has_coderabbit_review is False, (
        "A failed refresh after a push must not present the old review as current."
    )
    assert (
        cached.status,
        cached.title,
        cached.base_ref_name,
        cached.default_branch_name,
    ) == (
        "open",
        "Reviewed before the push",
        "main",
        "main",
    ), "A review freshness failure must retain the cached workflow and branch facts."
    assert caches.enrichment_error is not None, (
        "The failed refresh must remain observable."
    )


def _graphql_pr_entry(
    title: str,
    head_oid: str,
    review_oid: str,
) -> dict[str, object]:
    """Build one GraphQL repository selection containing a PR and CodeRabbit review.

    Returns
    -------
    dict[str, object]
        Repository alias payload matching ``read_pull_requests``.
    """
    return {
        "defaultBranchRef": {"name": "main"},
        "pullRequest": {
            "title": title,
            "state": "OPEN",
            "isDraft": False,
            "baseRefName": "main",
            "headRefName": f"feat/{head_oid}",
            "isCrossRepository": False,
            "mergedAt": None,
            "headRefOid": head_oid,
            "reviews": {
                "nodes": [
                    {
                        "author": {"login": "coderabbitai"},
                        "commit": {"oid": review_oid},
                        "state": "COMMENTED",
                    }
                ]
            },
        },
    }


@pytest.mark.parametrize(
    ("pr_state", "head_oid", "reviews", "expected"),
    [
        (
            "OPEN",
            "abc123",
            [
                GitHubReview(
                    author=GitHubActor(login="coderabbitai"),
                    commit=GitHubCommit(oid="ABC123"),
                    state="COMMENTED",
                )
            ],
            True,
        ),
        (
            "OPEN",
            "abc123",
            [
                GitHubReview(
                    author=GitHubActor(login="coderabbitai[bot]"),
                    commit=GitHubCommit(oid="abc123"),
                    state="CHANGES_REQUESTED",
                )
            ],
            True,
        ),
        (
            "OPEN",
            "def456",
            [
                GitHubReview(
                    author=GitHubActor(login="coderabbitai"),
                    commit=GitHubCommit(oid="abc123"),
                    state="COMMENTED",
                )
            ],
            False,
        ),
        (
            "OPEN",
            "abc123",
            [
                GitHubReview(
                    author=GitHubActor(login="coderabbitai"),
                    commit=GitHubCommit(oid="abc123"),
                    state="DISMISSED",
                ),
                GitHubReview(
                    author=GitHubActor(login="coderabbitai"),
                    commit=GitHubCommit(oid="abc123"),
                    state="PENDING",
                ),
                GitHubReview(
                    author=GitHubActor(login="octocat"),
                    commit=GitHubCommit(oid="abc123"),
                    state="COMMENTED",
                ),
            ],
            False,
        ),
        (
            "MERGED",
            "abc123",
            [
                GitHubReview(
                    author=GitHubActor(login="coderabbitai"),
                    commit=GitHubCommit(oid="abc123"),
                    state="COMMENTED",
                )
            ],
            False,
        ),
        ("OPEN", None, [], False),
    ],
)
def test_has_unpushed_coderabbit_review_rules(
    pr_state: str,
    head_oid: str | None,
    reviews: list[GitHubReview | None],
    *,
    expected: bool,
) -> None:
    """Only completed CodeRabbit reviews matching an open PR's current head qualify."""
    connection = GitHubReviewConnection(nodes=reviews)
    result = has_unpushed_coderabbit_review(
        pr_state=pr_state,
        head_ref_oid=head_oid,
        reviews=connection,
    )
    assert result is expected, (
        f"Unexpected review match for state={pr_state!r}, head={head_oid!r}."
    )


@pytest.mark.asyncio
async def test_read_pull_requests_decodes_head_oid_and_coderabbit_reviews(
    cmd_mox: CmdMox,
) -> None:
    """GraphQL batch queries select headRefOid and reviews and flag current reviews."""
    payload = {
        "data": {
            "p0": _graphql_pr_entry("Reviewed PR", "sha-current", "sha-current"),
            "p1": _graphql_pr_entry("Pushed after review", "sha-newer", "sha-older"),
        }
    }
    mock = (
        cmd_mox
        .mock("gh")
        .with_args("api", "graphql", "--input", "-")
        .returns(stdout=json.dumps(payload))
    )

    lookup = await read_pull_requests([PR_ONE, PR_TWO])

    request_body = json.loads(mock.invocations[0].stdin)
    query = request_body["query"]
    assert "headRefOid" in query, "GraphQL query must select headRefOid."
    expected_reviews = (
        'reviews(last:10,author:"coderabbitai[bot]")'
        "{nodes{author{login} commit{oid} state}}"
    )
    assert expected_reviews in query, (
        "GraphQL query must filter reviews to CodeRabbit so unrelated reviews "
        "cannot displace qualifying evidence."
    )
    assert query.count("{") == query.count("}"), "GraphQL braces must be balanced."
    assert lookup.is_partial is False, "Complete batch must not be marked partial."
    assert lookup.records[PR_ONE].has_coderabbit_review is True, (
        "Current head CodeRabbit review must set has_coderabbit_review=True."
    )
    assert lookup.records[PR_TWO].has_coderabbit_review is False, (
        "New push after CodeRabbit review must clear has_coderabbit_review."
    )


def _reviewed_stack_collector() -> tuple[Collector, RecordingStore]:
    """Build a collector whose stack tip has a current CodeRabbit review.

    Returns
    -------
    tuple[Collector, RecordingStore]
        Collector with cached stack facts and its recording store.
    """
    store = RecordingStore()
    collector = Collector.primary(
        typ.cast("Store", store),
        "workspace",
        options=CollectorOptions(github=False),
    )
    collector.enrichment.pr_cache[PR_ONE] = PullRequest(
        url=PR_ONE, status="open", title="Base", has_coderabbit_review=False
    )
    collector.enrichment.pr_cache[PR_TWO] = PullRequest(
        url=PR_TWO, status="open", title="Tip", has_coderabbit_review=True
    )
    collector.enrichment.pr_stack_cache[PR_ONE] = PullRequestStackFacts(
        repository="example/project",
        base_ref_name="main",
        head_ref_name="feat/base",
        is_same_repository=True,
        merged_at_epoch=None,
    )
    collector.enrichment.pr_stack_cache[PR_TWO] = PullRequestStackFacts(
        repository="example/project",
        base_ref_name="feat/base",
        head_ref_name="feat/tip",
        is_same_repository=True,
        merged_at_epoch=None,
    )
    return collector, store


@pytest.mark.asyncio
async def test_collector_projects_coderabbit_review_and_clears_on_merge() -> None:
    """Collector projects stack-tip CodeRabbit review and clears it once merged."""
    collector, store = _reviewed_stack_collector()
    assert (
        classify_primary_pr_coderabbit_review(
            [
                collector.enrichment.pr_cache[PR_ONE],
                collector.enrichment.pr_cache[PR_TWO],
            ],
            collector.enrichment.pr_stack_cache,
        )
        is True
    ), "Active stack tip review must classify as True."

    catalogue = CataloguePage(
        ok=True,
        workspace_id="workspace",
        sessions=[
            DiscoveredSession(
                id="sess-1",
                machine_id="m-1",
                title="Resume after CodeRabbit",
                pull_requests=[
                    PullRequestSummary(url=PR_ONE, status="open"),
                    PullRequestSummary(url=PR_TWO, status="open"),
                ],
            )
        ],
    )
    await collector.reconcile(catalogue)
    assert store.entries[-1].has_coderabbit_review is True, (
        "Reconciled CatalogueEntry must carry stack-tip has_coderabbit_review=True."
    )

    merged_catalogue = CataloguePage(
        ok=True,
        workspace_id="workspace",
        sessions=[
            DiscoveredSession(
                id="sess-1",
                machine_id="m-1",
                title="Resume after CodeRabbit",
                pull_requests=[PullRequestSummary(url=PR_TWO, status="merged")],
            )
        ],
    )
    await collector.reconcile(merged_catalogue)
    assert store.entries[-1].has_coderabbit_review is False, (
        "Merged PR must clear has_coderabbit_review even if cache held True."
    )


@pytest.mark.asyncio
async def test_storage_and_dump_expose_coderabbit_review(
    tmp_path: pathlib.Path,
) -> None:
    """Storage projections and /.json dump expose the CodeRabbit review indicator."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'rabbit.sqlite3'}", "ws-rabbit")
    await store.initialize()
    try:
        generation = await store.begin_generation()
        await store.catalogue(
            CatalogueEntry(
                session_id="sess-idle-cr",
                machine_id="m-1",
                title="Idle reviewed PR",
                archived=False,
                repo_full_name="leynos/ishiban",
                branch_name="feat/cr",
                pull_requests=[
                    PullRequest(
                        url=PR_ONE,
                        status="open",
                        title="Idle reviewed PR",
                        has_coderabbit_review=True,
                    )
                ],
                stage="refine",
                stage_reason="Open pull request.",
                has_coderabbit_review=True,
            ),
            generation,
        )
        snapshot = await store.activity_snapshot()
        sessions = typ.cast("list[dict[str, object]]", snapshot["sessions"])
        assert sessions[0]["hasCodeRabbitReview"] is True, (
            "Persisted projection must expose hasCodeRabbitReview=True."
        )
        sessions[0]["state"] = "idle"
        dump = build_dashboard_dump(snapshot, {}, generated_at="2026-12-09T21:00:00Z")
        tasks = typ.cast("list[dict[str, object]]", dump["tasks"])
        summary = typ.cast("dict[str, object]", dump["summary"])
        assert tasks[0]["hasCodeRabbitReview"] is True, (
            "Dashboard dump task must expose hasCodeRabbitReview."
        )
        assert summary["idleWithCodeRabbitReview"] == 1, (
            "Dashboard summary must count idle tasks with unpushed CodeRabbit reviews."
        )
    finally:
        await store.close()
