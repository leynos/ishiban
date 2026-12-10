"""Pure session projection updates applied inside journal transactions."""

import typing as typ

from ishiban.runtime_evidence import PersistedObservation, plan_observation, plan_turn

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain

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


def apply_catalogue(
    existing: SessionProjection | None,
    entry: domain.CatalogueEntry,
    generation: int,
) -> SessionProjection:
    """Merge read-only repository and pull-request metadata.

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
    primary_url = entry.primary_pr_url
    primary_base = entry.primary_pr_base_ref
    primary_default = entry.primary_pr_default_branch
    has_non_default = entry.has_non_default_pr_target
    if existing is not None and _can_retain_target(existing, entry):
        retained = _retained_target_facts(existing, entry)
        if retained is not None:
            primary_base, primary_default, has_non_default = retained
    existing_prs = _existing_pull_request_facts(projection)
    projection.update({
        "machineId": entry.machine_id,
        "title": entry.title,
        "archived": entry.archived,
        "repoFullName": entry.repo_full_name,
        "branchName": entry.branch_name,
        "parentSessionId": entry.parent_session_id,
        "createdAt": entry.created_at,
        "pullRequests": [
            _merged_pull_request_projection(request, existing_prs)
            for request in entry.pull_requests
        ],
        "primaryPrUrl": primary_url,
        "primaryPrBaseRef": primary_base,
        "primaryPrDefaultBranch": primary_default,
        "hasNonDefaultPrTarget": has_non_default,
        "stage": entry.stage,
        "stageReason": entry.stage_reason,
        "lastMetadataGeneration": generation,
    })
    return projection


def _can_retain_target(
    existing: SessionProjection, entry: domain.CatalogueEntry
) -> bool:
    """Report whether the same primary PR may retain persisted target facts.

    Returns
    -------
    bool
        Whether the existing projection may supply the missing target facts.
    """
    primary_url = entry.primary_pr_url
    return (
        entry.primary_pr_base_ref is None
        and bool(entry.pull_requests)
        and primary_url is not None
        and existing.get("primaryPrUrl") == primary_url
    )


def _retained_target_facts(
    existing: SessionProjection, entry: domain.CatalogueEntry
) -> tuple[str, str | None, bool] | None:
    """Return the retained base, default and non-default flag for a terminal PR.

    ``existing`` must already satisfy :func:`_can_retain_target`. A fresher
    repository default reclassifies the retained base; otherwise the persisted
    default and flag are reused.

    Returns
    -------
    tuple[str, str | None, bool] or None
        Retained facts, or ``None`` when the base itself is unavailable.
    """
    retained_base = existing.get("primaryPrBaseRef")
    if not isinstance(retained_base, str):
        return None
    if entry.primary_pr_default_branch is not None:
        default = entry.primary_pr_default_branch
        return (retained_base, default, retained_base != default)
    retained_default = existing.get("primaryPrDefaultBranch")
    default = retained_default if isinstance(retained_default, str) else None
    retained_flag = existing.get("hasNonDefaultPrTarget")
    flag = (
        retained_flag
        if isinstance(retained_flag, bool)
        else entry.has_non_default_pr_target
    )
    return (retained_base, default, flag)


def _existing_pull_request_facts(
    projection: SessionProjection,
) -> dict[str, dict[str, object]]:
    """Index existing per-PR facts by URL before replacing the association list.

    Returns
    -------
    dict[str, dict[str, object]]
        Existing encoded PR records keyed by their validated URL.
    """
    previous = projection.get("pullRequests")
    if not isinstance(previous, list):
        return {}
    facts: dict[str, dict[str, object]] = {}
    for item in previous:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if isinstance(url, str):
            facts[url] = typ.cast("dict[str, object]", item)
    return facts


def _merged_pull_request_projection(
    request: domain.PullRequest,
    existing_prs: cabc.Mapping[str, dict[str, object]],
) -> dict[str, object]:
    """Encode one PR, retaining earlier target facts the catalogue omitted.

    Returns
    -------
    dict[str, object]
        Camel-case PR record with available target-branch provenance.
    """
    encoded = _pull_request_projection(request)
    previous = existing_prs.get(request.url)
    if previous is not None:
        for key in ("baseRefName", "defaultBranchName"):
            if key not in encoded and key in previous:
                encoded[key] = previous[key]
    return encoded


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
