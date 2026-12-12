"""Verify the read-only ``GET /.json`` dashboard dump endpoint and pure assembly."""

import typing as typ

import hypothesis
import pytest
from falcon import testing
from hypothesis import strategies as st

from ishiban.api import create_app
from ishiban.dashboard_dump import (
    ALL_STAGES,
    DASHBOARD_SCHEMA,
    build_dashboard_dump,
)
from ishiban.dashboard_families import resolve_lody_url
from ishiban.domain import CatalogueEntry, Envelope, ObservedSession, PullRequest
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    import pathlib


def _sample_session(
    session_id: str,
    *,
    stage: str = "building",
    state: str = "running",
    parent_id: str | None = None,
) -> dict[str, object]:
    """Build one minimal public session dictionary for pure dump tests.

    Returns
    -------
    dict[str, object]
        Public session projection dictionary suitable for ``build_dashboard_dump``.
    """
    return {
        "sessionId": session_id,
        "parentSessionId": parent_id,
        "createdAt": "2026-12-09T10:00:00Z",
        "machineId": "machine-1",
        "title": f"Task {session_id}",
        "archived": False,
        "removed": False,
        "state": state,
        "source": "persisted",
        "freshness": "synced",
        "repoFullName": "leynos/ishiban",
        "branchName": f"feat/{session_id}",
        "stage": stage,
        "stageReason": "Pull request is draft",
        "pullRequests": [],
        "latestTurn": None,
        "activeTurns": [],
        "lastEvidenceGeneration": 1,
        "lastMetadataGeneration": 1,
        "lastObservedAt": 1_765_000_000_000,
        "lastEventId": 1,
    }


def _root_dashboard_entry() -> CatalogueEntry:
    """Build the stacked root task used by the dashboard dump fixture.

    Returns
    -------
    CatalogueEntry
        Root with a draft pull request and non-default target evidence.
    """
    return CatalogueEntry(
        session_id="root-1",
        machine_id="m1",
        title="Implement /.json dump",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="issue-93-dashboard-json-dump",
        pull_requests=[
            PullRequest(
                url="https://github.com/leynos/ishiban/pull/94",
                title="Add dashboard JSON dump",
                status="draft",
                base_ref_name="issue-85-task-context-menu-notes-status",
                default_branch_name="main",
            )
        ],
        stage="building",
        stage_reason="One non-plan PR is a draft",
        primary_pr_base_ref="issue-85-task-context-menu-notes-status",
        primary_pr_default_branch="main",
        has_non_default_pr_target=True,
    )


async def _seed_dashboard_store(tmp_path: pathlib.Path) -> Store:
    """Create a populated workspace store with grouped, archived, and annotated tasks.

    Returns
    -------
    Store
        Initialized store containing a root+child family, an archived task, and a note.
    """
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'journal.sqlite3'}", "ws-1")
    await store.initialize()
    generation = await store.begin_generation()
    await store.catalogue(_root_dashboard_entry(), generation)
    await store.catalogue(
        CatalogueEntry(
            session_id="child-1",
            parent_session_id="root-1",
            machine_id="m1",
            title="Child tab",
            archived=False,
            repo_full_name="leynos/ishiban",
            branch_name="issue-93-dashboard-json-dump",
            pull_requests=[],
            stage="planning",
            stage_reason="No associated PR",
        ),
        generation,
    )
    await store.ingest(
        Envelope(
            version=1,
            stream_id="s1",
            sequence=1,
            observed_at=1_765_000_000_000,
            workspace_id="ws-1",
            type="session.changed",
            session_id="child-1",
            session=ObservedSession(
                session_id="child-1",
                machine_id="m1",
                title="Child tab",
                archived=False,
                state="running",
                source="persisted",
                freshness="synced",
                latest_turn=None,
                active_turns=[],
            ),
        ),
        generation,
    )
    await store.catalogue(
        CatalogueEntry(
            session_id="archived-1",
            machine_id="m1",
            title="Old archived task",
            archived=True,
            repo_full_name="leynos/ishiban",
            branch_name="old",
            pull_requests=[],
            stage="merged",
            stage_reason="Merged",
        ),
        generation,
    )
    await store.annotations.save(
        "root-1", status="blocked", note="Waiting for upstream CI"
    )
    return store


def _assert_dashboard_structure(body: dict[str, typ.Any], baseline_cursor: int) -> None:
    """Check the dump identity, counters, and board placement."""
    expected_metadata = {
        "version": 1,
        "schema": DASHBOARD_SCHEMA,
        "workspaceId": "ws-1",
        "workspaceSlug": "leynos",
        "cursor": baseline_cursor,
        "rawSessionCount": 3,
    }
    assert {key: body[key] for key in expected_metadata} == expected_metadata, (
        "The dump must identify the workspace and its three committed sessions."
    )

    summary = body["summary"]
    assert summary["totalTasks"] == 2, (
        "Root and child must group into one task alongside the archived task."
    )
    assert summary["visibleTasks"] == 1, (
        "Default-visible summary must exclude archived tasks."
    )
    assert summary["archivedOrRemovedTasks"] == 1, (
        "Archived task count must be reported explicitly."
    )
    assert summary["byStage"]["building"] == 1, (
        "Visible task must count under its root context stage."
    )
    assert summary["byActivity"]["running"] == 1, (
        "Provisional running child tab must supply family activity."
    )
    assert summary["byTaskStatus"]["blocked"] == 1, (
        "Blocked annotation must increment byTaskStatus.blocked."
    )
    assert summary["nonDefaultPrTarget"] == 1, (
        "Non-default PR target must be counted in summary."
    )
    assert summary["withNotes"] == 1, "Non-empty note must be counted in summary."
    assert body["board"]["repositories"][0]["stages"]["building"] == ["root-1"], (
        "Board layout must place task root ID in its stage column."
    )


def _assert_dashboard_tasks(body: dict[str, typ.Any]) -> None:
    """Check grouped task details and the archived task's visibility."""
    tasks = {task["taskId"]: task for task in body["tasks"]}
    assert tasks["root-1"]["activitySessionId"] == "child-1", (
        "Running child tab must be selected as activitySessionId."
    )
    assert tasks["root-1"]["memberSessionIds"] == ["child-1", "root-1"], (
        "All grouped member IDs must be listed in deterministic order."
    )
    assert tasks["root-1"]["annotation"]["status"] == "blocked", (
        "Task record must embed its persisted annotation."
    )
    assert tasks["root-1"]["annotation"]["note"] == "Waiting for upstream CI", (
        "Task record must include its persisted note."
    )
    assert (
        tasks["root-1"]["lodyUrl"]
        == "https://lody.ai/leynos/sessions/root-1?tab=session%3Achild-1"
    ), "Canonical Lody URL must carry the active child tab query."
    assert tasks["archived-1"]["isVisibleByDefault"] is False, (
        "Archived tasks must remain in tasks with isVisibleByDefault=False."
    )


@pytest.mark.asyncio
async def test_dot_json_endpoint_serves_full_dump_over_static_assets(
    tmp_path: pathlib.Path,
) -> None:
    """GET /.json returns JSON ahead of static index.html and never moves cursor."""
    assets = tmp_path / "dist"
    assets.mkdir()
    (assets / "index.html").write_text("<html><body>Ishiban</body></html>", "utf-8")

    store = await _seed_dashboard_store(tmp_path)
    baseline_cursor = await store.current_cursor()
    app = create_app(store, assets=assets, workspace_slug="leynos")
    async with testing.ASGIConductor(app) as conductor:
        response = await conductor.simulate_get("/.json")
        assert response.status_code == 200, "GET /.json must return HTTP 200."
        assert "application/json" in response.headers.get("content-type", ""), (
            "GET /.json must return JSON rather than static index.html."
        )
        assert response.headers.get("cache-control") == "no-store", (
            "GET /.json must preserve the no-store response policy."
        )

        body = response.json
        _assert_dashboard_structure(body, baseline_cursor)
        _assert_dashboard_tasks(body)
        assert await store.current_cursor() == baseline_cursor, (
            "Reading GET /.json must never mutate the observation journal cursor."
        )


@pytest.mark.parametrize(
    ("context_id", "activity_id", "slug", "expected"),
    [
        ("root-1", "root-1", "leynos", "https://lody.ai/leynos/sessions/root-1"),
        (
            "root-1",
            "child-1",
            "leynos",
            "https://lody.ai/leynos/sessions/root-1?tab=session%3Achild-1",
        ),
        ("root-1", "child-1", None, "lody://session/child-1?workspace=ws-1"),
        ("..", "..", "leynos", None),
    ],
)
def test_resolve_lody_url_matches_web_native_and_dot_segment_rules(
    context_id: str, activity_id: str, slug: str | None, expected: str | None
) -> None:
    """Lody URL resolution handles web slugs, native fallbacks, and dot segments."""
    assert resolve_lody_url(context_id, activity_id, "ws-1", slug) == expected, (
        "Resolved Lody URL must match canonical web, native, and safety rules."
    )


def test_dashboard_dump_maps_background_tasks_and_exceptions() -> None:
    """Idle background work maps to awaiting_background and splits exceptions."""
    bg_session = _sample_session("s-bg", stage="refine", state="idle")
    bg_session["hasBackgroundTask"] = True
    bg_session["backgroundTaskSources"] = ["schedule"]
    unclassified = _sample_session("s-unc", stage="unclassified", state="unknown")
    unclassified["repoFullName"] = None
    snapshot: dict[str, object] = {
        "workspaceId": "ws-2",
        "cursor": 7,
        "collector": {
            "state": "following",
            "generation": 2,
            "lastError": None,
            "lastReceivedAt": "2026-12-09T20:00:00Z",
        },
        "sessions": [bg_session, unclassified],
    }
    dump = build_dashboard_dump(
        snapshot, {}, workspace_slug="leynos", generated_at="2026-12-09T21:00:00Z"
    )
    assert dump["generatedAt"] == "2026-12-09T21:00:00Z", (
        "Explicit generated_at must be preserved."
    )
    summary = typ.cast("dict[str, typ.Any]", dump["summary"])
    assert summary["byActivity"]["awaiting_background"] == 1, (
        "Idle session with background work must count as awaiting_background."
    )
    board = typ.cast("dict[str, typ.Any]", dump["board"])
    assert board["exceptions"]["unclassified"] == ["s-unc"], (
        "Unclassified tasks must appear in board.exceptions.unclassified."
    )


@hypothesis.given(
    stages=st.lists(st.sampled_from(ALL_STAGES), max_size=20),
)
def test_summary_stage_counts_partition_visible_tasks(stages: list[str]) -> None:
    """Sum of summary.byStage always equals summary.visibleTasks and board placement."""
    sessions = [
        _sample_session(f"task-{idx}", stage=stage) for idx, stage in enumerate(stages)
    ]
    snapshot: dict[str, object] = {
        "workspaceId": "ws-prop",
        "cursor": len(stages),
        "collector": {
            "state": "following",
            "generation": 1,
            "lastError": None,
            "lastReceivedAt": None,
        },
        "sessions": sessions,
    }
    dump = build_dashboard_dump(snapshot, {}, generated_at="2026-12-09T21:00:00Z")
    summary = typ.cast("dict[str, typ.Any]", dump["summary"])
    board = typ.cast("dict[str, typ.Any]", dump["board"])
    board_task_count = (
        sum(repo["taskCount"] for repo in board["repositories"])
        + len(board["exceptions"]["unclassified"])
        + len(board["exceptions"]["closed"])
    )
    assert sum(summary["byStage"].values()) == summary["visibleTasks"], (
        "Stage counts must sum to visibleTasks."
    )
    assert board_task_count == summary["visibleTasks"], (
        "Every visible task must appear once in board repositories or exceptions."
    )
