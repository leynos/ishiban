"""Assemble a read-only full dashboard JSON dump for agent consumption.

For example, ``GET /.json`` combines the cursor-consistent workspace snapshot,
cached activity, logical session-family grouping, board layout, and persistent
task annotations into one self-contained JSON document without spawning
subprocesses or advancing the observation cursor.
"""

import datetime as dt
import typing as typ

from ishiban.dashboard_families import (
    ACTIVITIES,
    group_families,
    has_current_recency,
    resolve_lody_url,
    select_activity_member,
)
from ishiban.domain import TASK_STATUSES
from ishiban.public_projection import public_session
from ishiban.runtime_evidence import effective_activity_state

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from falcon import asgi

    from ishiban.storage import Store

DASHBOARD_SCHEMA = "ishiban.dashboard.v1"
REPOSITORY_UNAVAILABLE = "Repository not supplied"

WORKFLOW_STAGES: tuple[str, ...] = (
    "planning",
    "ready",
    "building",
    "refine",
    "merged",
)
ALL_STAGES: tuple[str, ...] = (*WORKFLOW_STAGES, "unclassified", "closed")
STAGE_ORDER: dict[str, int] = {stage: idx for idx, stage in enumerate(ALL_STAGES)}


def _export_activity(session: cabc.Mapping[str, object]) -> str:
    """Map shared runtime activity policy into the export's fixed vocabulary.

    Returns
    -------
    str
        A supported dashboard activity, or ``unknown`` for saved legacy values.
    """
    raw = str(session.get("state", "unknown")).lower()
    state = effective_activity_state(
        raw, has_background_task=session.get("hasBackgroundTask") is True
    )
    return state if state in ACTIVITIES else "unknown"


def _task_activity_fields(
    root_id: str,
    activity_session: dict[str, object],
    workspace_id: str,
    workspace_slug: str | None,
) -> dict[str, object]:
    """Extract activity, turn, background-work, and link fields for one task.

    Returns
    -------
    dict[str, object]
        Activity-side fields merged into the exported logical task record.
    """
    activity_id = str(activity_session["sessionId"])
    latest_turn = activity_session.get("latestTurn")
    active_turns = activity_session.get("activeTurns")
    active_turn_list = active_turns if isinstance(active_turns, list) else []
    lody_url = (
        None
        if activity_session.get("source") == "demo"
        else resolve_lody_url(root_id, activity_id, workspace_id, workspace_slug)
    )
    return {
        "activitySessionId": activity_id,
        "activityTitle": activity_session.get("title", ""),
        "activity": _export_activity(activity_session),
        "source": activity_session.get("source", "metadata"),
        "activitySource": activity_session.get("activitySource"),
        "freshness": activity_session.get("freshness", "unavailable"),
        "lastTurnFailed": (
            isinstance(latest_turn, dict) and latest_turn.get("state") == "failed"
        ),
        "latestTurn": latest_turn,
        "activeTurns": active_turn_list,
        "activeTurnCount": activity_session.get(
            "activeTurnCount", len(active_turn_list)
        ),
        "activeTurnsTruncated": activity_session.get("activeTurnsTruncated", False),
        "activeTurnsRevision": activity_session.get("activeTurnsRevision"),
        "hasBackgroundTask": bool(activity_session.get("hasBackgroundTask")),
        "backgroundTaskSources": activity_session.get("backgroundTaskSources", []),
        "lodyUrl": lody_url,
        "lastEvidenceGeneration": activity_session.get("lastEvidenceGeneration"),
        "lastActivityEventId": activity_session.get("lastActivityEventId"),
        "lastObservedAt": activity_session.get("lastObservedAt"),
        "lastEventId": activity_session.get("lastEventId", 0),
    }


def _family_annotation(
    root_id: str,
    members: list[dict[str, object]],
    annotations: cabc.Mapping[str, dict[str, object]],
) -> dict[str, object] | None:
    """Choose the root's annotation, then the first annotated former member.

    For example, a child note remains visible when its parent appears, while
    a saved parent note takes precedence if both records exist.

    Returns
    -------
    dict[str, object] or None
        The selected annotation from the stable family member order.
    """
    root_annotation = annotations.get(root_id)
    if root_annotation is not None:
        return root_annotation
    for member in members:
        annotation = annotations.get(str(member["sessionId"]))
        if annotation is not None:
            return annotation
    return None


def _task_record(
    family: tuple[str, dict[str, object], list[dict[str, object]]],
    annotations: cabc.Mapping[str, dict[str, object]],
    *,
    workspace_id: str,
    workspace_slug: str | None,
) -> dict[str, object]:
    """Build one agent-friendly logical task record from a grouped family.

    Returns
    -------
    dict[str, object]
        Self-contained task dictionary combining context, activity, and notes.
    """
    root_id, context, members = family
    recency_incomplete = len(members) > 1 and any(
        not has_current_recency(member) for member in members
    )
    activity_session = select_activity_member(
        members, recency_incomplete=recency_incomplete
    )
    is_archived = bool(context.get("archived"))
    is_removed = all(bool(member.get("removed")) for member in members)
    return {
        "taskId": root_id,
        "title": context.get("title", ""),
        "repository": context.get("repoFullName"),
        "branchName": context.get("branchName"),
        "stage": context.get("stage", "unclassified"),
        "stageReason": context.get("stageReason", ""),
        "archived": is_archived,
        "removed": is_removed,
        "isVisibleByDefault": not is_archived and not is_removed,
        "hasNonDefaultPrTarget": bool(context.get("hasNonDefaultPrTarget")),
        "primaryPrUrl": context.get("primaryPrUrl"),
        "hasCodeRabbitReview": bool(context.get("hasCodeRabbitReview")),
        "primaryPrBaseRef": context.get("primaryPrBaseRef"),
        "primaryPrDefaultBranch": context.get("primaryPrDefaultBranch"),
        "pullRequests": context.get("pullRequests", []),
        "annotation": _family_annotation(root_id, members, annotations),
        "memberSessionIds": [str(member["sessionId"]) for member in members],
        "memberCount": len(members),
        "recencyIncomplete": recency_incomplete,
        **_task_activity_fields(
            root_id, activity_session, workspace_id, workspace_slug
        ),
    }


def _task_sort_key(task: dict[str, object]) -> tuple[int, str, int, str]:
    """Sort visible tasks first, then by repository, workflow stage, and task ID.

    Returns
    -------
    tuple[int, str, int, str]
        Deterministic sort key for the exported task list.
    """
    visible_rank = 0 if task["isVisibleByDefault"] else 1
    repo = str(task["repository"] or REPOSITORY_UNAVAILABLE).lower()
    stage_rank = STAGE_ORDER.get(str(task["stage"]), len(ALL_STAGES))
    return (visible_rank, repo, stage_rank, str(task["taskId"]))


def _build_board(visible_tasks: cabc.Sequence[dict[str, object]]) -> dict[str, object]:
    """Group default-visible task IDs into repository workflow columns and exceptions.

    Returns
    -------
    dict[str, object]
        Structured ``repositories`` and ``exceptions`` layout matching the UI.
    """
    by_repo: dict[str, dict[str, list[str]]] = {}
    exceptions: dict[str, list[str]] = {"unclassified": [], "closed": []}
    for task in visible_tasks:
        task_id = str(task["taskId"])
        stage = str(task["stage"])
        if stage in exceptions:
            exceptions[stage].append(task_id)
            continue
        repo_name = str(task["repository"] or REPOSITORY_UNAVAILABLE)
        stages = by_repo.setdefault(repo_name, {name: [] for name in WORKFLOW_STAGES})
        if stage in stages:
            stages[stage].append(task_id)
    repositories = [
        {
            "name": name,
            "taskCount": sum(len(ids) for ids in by_repo[name].values()),
            "stages": by_repo[name],
        }
        for name in sorted(by_repo, key=str.lower)
    ]
    return {"repositories": repositories, "exceptions": exceptions}


def _tally_annotation(annotation: object, by_task_status: dict[str, int]) -> int:
    """Record status counts for one task annotation and return 1 if it has a note.

    Returns
    -------
    int
        ``1`` when the annotation carries a non-empty note, otherwise ``0``.
    """
    if not isinstance(annotation, dict):
        return 0
    status = annotation.get("status")
    if isinstance(status, str) and status in by_task_status:
        by_task_status[status] += 1
    return 1 if str(annotation.get("note", "")).strip() else 0


def _build_summary(
    tasks: cabc.Sequence[dict[str, object]],
    visible_tasks: cabc.Sequence[dict[str, object]],
) -> dict[str, object]:
    """Compute pre-aggregated dashboard counts for fast agent triage.

    Returns
    -------
    dict[str, object]
        Counts by visibility, stage, activity, task status, errors, and notes.
    """
    by_stage = dict.fromkeys(ALL_STAGES, 0)
    by_activity = dict.fromkeys(ACTIVITIES, 0)
    by_task_status = dict.fromkeys(sorted(TASK_STATUSES), 0)
    repositories: set[str] = set()
    failed_count = 0
    non_default_count = 0
    coderabbit_count = 0
    note_count = 0
    for task in visible_tasks:
        repositories.add(str(task["repository"] or REPOSITORY_UNAVAILABLE))
        stage = str(task["stage"])
        by_stage[stage] = by_stage.get(stage, 0) + 1
        activity = str(task["activity"])
        by_activity[activity] = by_activity.get(activity, 0) + 1
        failed_count += int(bool(task["lastTurnFailed"]))
        non_default_count += int(bool(task["hasNonDefaultPrTarget"]))
        coderabbit_count += int(
            activity == "idle" and bool(task["hasCodeRabbitReview"])
        )
        note_count += _tally_annotation(task["annotation"], by_task_status)
    return {
        "totalTasks": len(tasks),
        "visibleTasks": len(visible_tasks),
        "archivedOrRemovedTasks": len(tasks) - len(visible_tasks),
        "repositories": len(repositories),
        "byStage": by_stage,
        "byActivity": by_activity,
        "byTaskStatus": by_task_status,
        "failedLastTurn": failed_count,
        "nonDefaultPrTarget": non_default_count,
        "idleWithCodeRabbitReview": coderabbit_count,
        "withNotes": note_count,
    }


def build_dashboard_dump(
    snapshot: cabc.Mapping[str, object],
    annotations: cabc.Mapping[str, dict[str, object]],
    *,
    generated_at: str,
    workspace_slug: str | None = None,
) -> dict[str, object]:
    """Build the complete JSON dashboard dump from snapshot and annotation data.

    Parameters
    ----------
    snapshot : Mapping[str, object]
        Workspace snapshot returned by ``Store.activity_snapshot()``.
    annotations : Mapping[str, dict[str, object]]
        Persisted task annotations keyed by canonical family root ID.
    workspace_slug : str or None, optional
        Configured web-facing Lody workspace slug, if available.
    generated_at : str
        UTC timestamp supplied by the HTTP composition edge.

    Returns
    -------
    dict[str, object]
        Full JSON-serializable dashboard payload for agents.
    """
    workspace_id = str(snapshot["workspaceId"])
    raw_sessions = typ.cast("list[dict[str, object]]", snapshot["sessions"])
    public_sessions = [public_session(session) for session in raw_sessions]
    families = group_families(public_sessions)
    tasks = sorted(
        (
            _task_record(
                family,
                annotations,
                workspace_id=workspace_id,
                workspace_slug=workspace_slug,
            )
            for family in families
        ),
        key=_task_sort_key,
    )
    visible_tasks = [task for task in tasks if task["isVisibleByDefault"]]
    return {
        "version": 1,
        "schema": DASHBOARD_SCHEMA,
        "generatedAt": generated_at,
        "workspaceId": workspace_id,
        "workspaceSlug": workspace_slug,
        "cursor": snapshot["cursor"],
        "collector": snapshot["collector"],
        "activityLastKnown": typ.cast("dict[str, object]", snapshot["collector"]).get(
            "state"
        )
        != "following",
        "rawSessionCount": len(public_sessions),
        "summary": _build_summary(tasks, visible_tasks),
        "board": _build_board(visible_tasks),
        "tasks": tasks,
        "annotations": dict(annotations),
    }


class DashboardDumpResource:
    """Serve ``GET /.json`` with a read-only full JSON dump of the dashboard."""

    def __init__(self, store: Store, workspace_slug: str | None = None) -> None:
        """Bind the dashboard dump resource to the workspace store."""
        self.store = store
        self.workspace_slug = workspace_slug

    async def on_get(self, _req: asgi.Request, resp: asgi.Response) -> None:
        """Return the cursor-consistent full dashboard JSON dump."""
        snapshot = await self.store.activity_snapshot()
        annotations = await self.store.annotations.list_all()
        generated_at = (
            dt.datetime
            .fromtimestamp(self.store.wall_clock(), dt.UTC)
            .isoformat()
            .replace("+00:00", "Z")
        )
        resp.media = build_dashboard_dump(
            snapshot,
            annotations,
            generated_at=generated_at,
            workspace_slug=self.workspace_slug,
        )
