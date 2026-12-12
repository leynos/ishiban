"""Pure session projection updates applied inside journal transactions."""

import typing as typ

import msgspec

from ishiban import domain
from ishiban.primary_pr import PersistedCatalogueFacts, RetainedPrTarget
from ishiban.runtime_evidence import PersistedObservation, plan_observation, plan_turn
from ishiban.storage import projection_evidence as evidence

type SessionProjection = dict[str, object]


def empty_session(session_id: str, machine_id: str = "") -> SessionProjection:
    """Return an unclassified session with no persisted evidence.

    Returns
    -------
    SessionProjection
        The complete public session shape with unknown activity and stage.
    """
    return {
        "sessionId": session_id,
        "machineId": machine_id,
        "title": "",
        "archived": False,
        "removed": False,
        "state": "unknown",
        "source": "metadata",
        "freshness": "unavailable",
        "repoFullName": None,
        "parentSessionId": None,
        "createdAt": None,
        "branchName": None,
        "stage": "unclassified",
        "stageReason": "No catalogue entry is available.",
        "pullRequests": [],
        "primaryPrUrl": None,
        "primaryPrBaseRef": None,
        "primaryPrDefaultBranch": None,
        "hasNonDefaultPrTarget": False,
        "hasCodeRabbitReview": False,
        "hasBackgroundTask": False,
        "backgroundTaskSources": [],
        "latestHistoryAt": None,
        "recencyChecked": False,
        "recencyActivityEventId": 0,
        "recencyCheckedMessageAt": None,
        "lastMessageAt": None,
        "latestTurn": None,
        "activeTurns": [],
        "lastEvidenceGeneration": None,
        "lastMetadataGeneration": None,
        "lastObservedAt": None,
        "lastEventId": 0,
    }


def apply_observation(
    existing: SessionProjection | None,
    observed: domain.ObservedSession,
    generation: int,
    observed_at: int,
) -> SessionProjection:
    """Merge persisted evidence or metadata without erasing known outcomes.

    Returns
    -------
    SessionProjection
        The updated session while preserving durable state on metadata input.
    """
    projection = (
        empty_session(observed.session_id, observed.machine_id)
        if existing is None
        else dict(existing)
    )
    projection.update({
        "sessionId": observed.session_id,
        "machineId": observed.machine_id,
        "title": observed.title,
        "archived": observed.archived,
        "removed": False,
        "source": observed.source,
        "freshness": observed.freshness,
    })

    plan = plan_observation(observed, generation, observed_at)
    if isinstance(plan, PersistedObservation):
        projection.pop("activitySource", None)
        projection.update({
            "state": plan.state,
            "latestTurn": _turn_projection(plan.latest_turn),
            "activeTurns": [_turn_projection(turn) for turn in plan.active_turns],
            "lastEvidenceGeneration": plan.generation,
            "lastObservedAt": plan.observed_at,
        })
    else:
        projection["lastMetadataGeneration"] = plan.generation
        if existing is None:
            projection["state"] = "unknown"
    return projection


def apply_turn_event(
    existing: SessionProjection | None,
    envelope: domain.Envelope,
    generation: int,
) -> SessionProjection:
    """Apply one named turn transition, including unmatched finishes.

    Returns
    -------
    SessionProjection
        The session with the named turn's latest transition applied.
    """
    session_id = envelope.session_id or ""
    projection = empty_session(session_id) if existing is None else dict(existing)
    plan = plan_turn(envelope, generation)
    active_turns = [
        item
        for item in _projection_list(projection, "activeTurns")
        if _projection_string(item, "userTurnId") != plan.retire_user_turn_id
    ]
    if plan.active_turn is not None:
        active_turns.append(encode_turn_fields(plan.active_turn))

    projection.pop("activitySource", None)
    projection.update({
        "removed": False,
        "source": "persisted",
        "freshness": "synced",
        "latestTurn": encode_turn_fields(plan.latest_turn),
        "activeTurns": active_turns,
        "lastEvidenceGeneration": plan.generation,
        "lastObservedAt": plan.observed_at,
    })
    return projection


def apply_quiet_activity(
    existing: SessionProjection,
    observed: domain.ObservedSession,
    generation: int,
    observed_at: int,
) -> SessionProjection:
    """Apply collector-discovered activity for an unknown session without pulsing.

    Returns
    -------
    SessionProjection
        The updated projection marked with ``activitySource == "collector"``.
    """
    projection = apply_observation(existing, observed, generation, observed_at)
    projection["activitySource"] = "collector"
    return projection


def apply_recency(
    existing: SessionProjection,
    *,
    latest_history_at: str | None,
    activity_event_id: int,
    message_at: float | None,
) -> SessionProjection:
    """Record confirmed ``lody session show`` recency for a session watermark.

    Returns
    -------
    SessionProjection
        Copy of ``existing`` with updated recency fields only.
    """
    projection = dict(existing)
    projection["latestHistoryAt"] = latest_history_at
    projection["recencyChecked"] = True
    projection["recencyActivityEventId"] = activity_event_id
    projection["recencyCheckedMessageAt"] = message_at
    return projection


def apply_removal(
    existing: SessionProjection | None, session_id: str
) -> SessionProjection:
    """Tombstone a session while retaining its current evidence and turns.

    Returns
    -------
    SessionProjection
        The retained session with ``removed`` set to true.
    """
    projection = empty_session(session_id) if existing is None else dict(existing)
    projection["removed"] = True
    return projection


def decode_catalogue_facts(
    projection: SessionProjection | None,
) -> PersistedCatalogueFacts:
    """Translate one persisted projection into domain catalogue facts.

    The storage adapter owns the camel-case projection keys, so collector
    commands consume only domain records. An absent projection decodes to an
    empty fact set.

    Returns
    -------
    PersistedCatalogueFacts
        Persisted primary target and per-PR facts.
    """
    if projection is None:
        return PersistedCatalogueFacts(target=None, pull_requests={})
    primary_url = projection.get("primaryPrUrl")
    return PersistedCatalogueFacts(
        target=_persisted_pr_target(projection),
        pull_requests=_existing_pull_request_facts(projection),
        primary_url=primary_url if isinstance(primary_url, str) else None,
    )


def apply_catalogue(
    existing: SessionProjection | None,
    entry: domain.CatalogueEntry,
    generation: int,
) -> SessionProjection:
    """Project one already-resolved catalogue entry into public shape.

    Returns
    -------
    SessionProjection
        The session with catalogue fields and metadata generation updated.
    """
    projection = (
        empty_session(entry.session_id, entry.machine_id)
        if existing is None
        else dict(existing)
    )
    projection.update({
        "machineId": entry.machine_id,
        "title": entry.title,
        "archived": entry.archived,
        "repoFullName": entry.repo_full_name,
        "branchName": entry.branch_name,
        "parentSessionId": entry.parent_session_id,
        "createdAt": entry.created_at,
        "lastMessageAt": entry.last_message_at,
        "pullRequests": [
            _pull_request_projection(request) for request in entry.pull_requests
        ],
        "primaryPrUrl": entry.primary_pr_url,
        "primaryPrBaseRef": entry.primary_pr_base_ref,
        "primaryPrDefaultBranch": entry.primary_pr_default_branch,
        "hasNonDefaultPrTarget": entry.has_non_default_pr_target,
        "hasCodeRabbitReview": entry.has_coderabbit_review,
        "hasBackgroundTask": entry.has_background_task,
        "backgroundTaskSources": list(entry.background_task_sources),
        "stage": entry.stage,
        "stageReason": entry.stage_reason,
        "lastMetadataGeneration": generation,
    })
    if existing is not None and existing.get("lastMessageAt") != entry.last_message_at:
        revision = evidence.projection_message_revision(existing) + 1
        projection[evidence.MESSAGE_EVIDENCE_REVISION_KEY] = revision
    if existing is None:
        return projection
    if (
        existing.get("recencyChecked") is True
        and existing.get("recencyCheckedMessageAt") != entry.last_message_at
    ):
        projection["recencyChecked"] = False
    return projection


def _persisted_pr_target(projection: SessionProjection) -> RetainedPrTarget | None:
    """Decode persisted target facts for the domain retention policy.

    Returns
    -------
    RetainedPrTarget or None
        Typed facts when the projection stores a PR URL and base ref, else
        ``None``.
    """
    url = projection.get("primaryPrUrl")
    base_ref = projection.get("primaryPrBaseRef")
    if not isinstance(url, str) or not isinstance(base_ref, str):
        return None
    default_branch = projection.get("primaryPrDefaultBranch")
    flag = projection.get("hasNonDefaultPrTarget")
    return RetainedPrTarget(
        url=url,
        base_ref_name=base_ref,
        default_branch_name=default_branch if isinstance(default_branch, str) else None,
        targets_non_default_branch=flag if isinstance(flag, bool) else None,
    )


def _existing_pull_request_facts(
    projection: SessionProjection,
) -> dict[str, domain.PullRequest]:
    """Decode existing per-PR facts by URL before replacing the association list.

    Returns
    -------
    dict[str, domain.PullRequest]
        Decoded PR facts keyed by their validated URL.
    """
    previous = projection.get("pullRequests")
    if not isinstance(previous, list):
        return {}
    facts: dict[str, domain.PullRequest] = {}
    for item in previous:
        if not isinstance(item, dict):
            continue
        try:
            decoded = msgspec.convert(item, type=domain.PullRequest)
        except msgspec.ValidationError:
            continue
        facts[decoded.url] = decoded
    return facts


def _pull_request_projection(request: domain.PullRequest) -> dict[str, object]:
    """Encode a pull request with optional target-branch facts when supplied.

    Returns
    -------
    dict[str, object]
        Camel-case PR record with omitted unavailable target-branch keys.
    """
    encoded: dict[str, object] = {
        "url": request.url,
        "title": request.title,
        "status": request.status,
    }
    if request.base_ref_name is not None:
        encoded["baseRefName"] = request.base_ref_name
    if request.default_branch_name is not None:
        encoded["defaultBranchName"] = request.default_branch_name
    if request.has_coderabbit_review:
        encoded["hasCodeRabbitReview"] = True
    return encoded


def _turn_projection(turn: domain.Turn | None) -> dict[str, object] | None:
    """Convert a typed turn to its bounded camel-case public shape.

    Returns
    -------
    dict[str, object] or None
        A JSON-ready turn projection, or ``None`` when no turn is known.
    """
    return None if turn is None else encode_turn_fields(turn)


def encode_turn_fields(
    turn: domain.Turn, *, include_empty_error: bool = False
) -> dict[str, object]:
    """Encode public turn facts for projections and retained history.

    For example, absent duration and assistant identity omit those JSON keys.
    Retained history can preserve an empty stored error string when requested.

    Returns
    -------
    dict[str, object]
        Required identity and state with only available optional fields.
    """
    projection: dict[str, object] = {
        "userTurnId": turn.user_turn_id,
        "state": turn.state,
    }
    if turn.assistant_turn_id is not None:
        projection["assistantTurnId"] = turn.assistant_turn_id
    if turn.duration_ms is not None:
        projection["durationMs"] = turn.duration_ms
    error = turn.error
    if turn.state != "failed":
        return projection
    if not isinstance(error, str):
        return projection
    if error or include_empty_error:
        projection["error"] = error[:4096]
    return projection


def _projection_list(projection: SessionProjection, key: str) -> list[object]:
    """Return a projection list while keeping JSON input narrowly typed.

    Returns
    -------
    list[object]
        The list value, or an empty list for a missing or invalid field.
    """
    value = projection.get(key)
    return typ.cast("list[object]", value) if isinstance(value, list) else []


def _projection_string(projection: object, key: str) -> str:
    """Read a string field from a decoded projection object.

    Returns
    -------
    str
        The field value, or an empty string when it is missing or non-string.
    """
    if not isinstance(projection, dict):
        return ""
    value = typ.cast("dict[str, object]", projection).get(key)
    return value if isinstance(value, str) else ""
