"""Pure session projection updates applied inside journal transactions."""

import typing as typ

import msgspec

from ishiban import domain
from ishiban.primary_pr import (
    PrimaryPrTarget,
    RetainedPrTarget,
    restore_primary_target,
    retain_primary_pr_target,
)
from ishiban.runtime_evidence import PersistedObservation, plan_observation, plan_turn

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
        active_turns.append(_turn_fields(plan.active_turn))

    projection.update({
        "removed": False,
        "source": "persisted",
        "freshness": "synced",
        "latestTurn": _turn_fields(plan.latest_turn),
        "activeTurns": active_turns,
        "lastEvidenceGeneration": plan.generation,
        "lastObservedAt": plan.observed_at,
    })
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


def resolve_catalogue_entry(
    existing: SessionProjection | None,
    entry: domain.CatalogueEntry,
) -> domain.CatalogueEntry:
    """Apply retention and restoration policy before persistence.

    The collector calls this command-layer resolver so ``apply_catalogue``
    remains a shape projection of an already-resolved entry.

    Returns
    -------
    domain.CatalogueEntry
        The entry with retained target and per-PR facts restored.
    """
    projection = (
        empty_session(entry.session_id, entry.machine_id)
        if existing is None
        else dict(existing)
    )
    target = retain_primary_pr_target(
        _persisted_pr_target(projection),
        PrimaryPrTarget(
            url=entry.primary_pr_url,
            base_ref_name=entry.primary_pr_base_ref,
            default_branch_name=entry.primary_pr_default_branch,
            targets_non_default_branch=entry.has_non_default_pr_target,
        ),
        has_pull_requests=bool(entry.pull_requests),
    )
    existing_prs = _existing_pull_request_facts(projection)
    retained = [
        domain.retain_pull_request_facts(request, existing_prs.get(request.url))
        for request in entry.pull_requests
    ]
    target = restore_primary_target(
        target,
        next(
            (fact for fact in retained if fact.url == target.url),
            None,
        )
        if target.url is not None
        else None,
    )
    return msgspec.structs.replace(
        entry,
        pull_requests=retained,
        primary_pr_url=target.url,
        primary_pr_base_ref=target.base_ref_name,
        primary_pr_default_branch=target.default_branch_name,
        has_non_default_pr_target=target.targets_non_default_branch,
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
        "pullRequests": [
            _pull_request_projection(request) for request in entry.pull_requests
        ],
        "primaryPrUrl": entry.primary_pr_url,
        "primaryPrBaseRef": entry.primary_pr_base_ref,
        "primaryPrDefaultBranch": entry.primary_pr_default_branch,
        "hasNonDefaultPrTarget": entry.has_non_default_pr_target,
        "stage": entry.stage,
        "stageReason": entry.stage_reason,
        "lastMetadataGeneration": generation,
    })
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
    return encoded


def _turn_projection(turn: domain.Turn | None) -> dict[str, object] | None:
    """Convert a typed turn to its bounded camel-case public shape.

    Returns
    -------
    dict[str, object] or None
        A JSON-ready turn projection, or ``None`` when no turn is known.
    """
    return None if turn is None else _turn_fields(turn)


def _turn_fields(turn: domain.Turn) -> dict[str, object]:
    """Encode the shared turn shape for snapshots and incremental events.

    For example, absent duration and assistant identity omit those JSON keys.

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
    if turn.state == "failed" and turn.error:
        projection["error"] = turn.error[:4096]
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
