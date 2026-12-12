"""Choose typed runtime evidence transitions before JSON projection encoding."""

import dataclasses

import msgspec

from ishiban.domain import Envelope, ObservedSession, Turn

STALE_ACTIVE_STATES = frozenset({"running", "pending", "waiting"})


@dataclasses.dataclass(frozen=True, slots=True)
class ProjectionEvidence:
    """Typed runtime facts needed to decide whether active evidence is stale."""

    removed: bool
    state: str
    evidence_generation: int | None
    activity_watermark: int | None


@dataclasses.dataclass(frozen=True, slots=True)
class TargetedProjectionEvidence:
    """Typed saved metadata and terminal turn state for targeted replacement."""

    machine_id: str | None
    title: str | None
    archived: bool | None
    latest_turn_state: str | None


def reconcile_targeted_evidence(
    previous: TargetedProjectionEvidence, observed: ObservedSession
) -> ObservedSession | None:
    """Keep newer metadata and refuse to erase a proven failed turn.

    Returns
    -------
    ObservedSession or None
        A safe persisted observation, or ``None`` when it would erase failure.
    """
    if previous.latest_turn_state == "failed" and observed.latest_turn is None:
        return None
    return msgspec.structs.replace(
        observed,
        machine_id=previous.machine_id
        if previous.machine_id is not None
        else observed.machine_id,
        title=previous.title if previous.title is not None else observed.title,
        archived=previous.archived
        if previous.archived is not None
        else observed.archived,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class PersistedObservation:
    """Replace runtime evidence from a verified persisted observation."""

    state: str
    latest_turn: Turn | None
    active_turns: tuple[Turn, ...]
    generation: int
    observed_at: int


@dataclasses.dataclass(frozen=True, slots=True)
class MetadataObservation:
    """Preserve prior runtime evidence and advance metadata provenance only."""

    generation: int


type ObservationPlan = PersistedObservation | MetadataObservation


@dataclasses.dataclass(frozen=True, slots=True)
class TurnPlan:
    """Set the latest turn, retire its prior versions, and optionally reopen."""

    latest_turn: Turn
    retire_user_turn_id: str
    active_turn: Turn | None
    generation: int
    observed_at: int


def plan_observation(
    observed: ObservedSession, generation: int, observed_at: int
) -> ObservationPlan:
    """Choose runtime replacement or metadata-only preservation.

    For example, a metadata refresh after a persisted failure yields only a
    metadata generation; the storage adapter keeps the earlier failed turn.

    Returns
    -------
    ObservationPlan
        Typed evidence to apply without coupling policy to public JSON keys.
    """
    if observed.source != "persisted":
        return MetadataObservation(generation)
    return PersistedObservation(
        state=observed.state,
        latest_turn=observed.latest_turn,
        active_turns=tuple(observed.active_turns),
        generation=generation,
        observed_at=observed_at,
    )


def plan_turn(envelope: Envelope, generation: int) -> TurnPlan:
    """Choose one named turn transition without inferring session activity.

    For example, finishing an unseen turn still sets the latest terminal turn;
    starting the same identity later retires its old active version.

    Returns
    -------
    TurnPlan
        Typed latest and active turns with the retirement identity and time.
    """
    is_start = envelope.type == "turn.started"
    state = "running" if is_start else envelope.outcome or "unknown"
    user_turn_id = envelope.user_turn_id or ""
    latest = Turn(
        user_turn_id=user_turn_id,
        state=state,
        assistant_turn_id=envelope.assistant_turn_id,
        duration_ms=envelope.duration_ms,
        error=envelope.error if state == "failed" else None,
    )
    return TurnPlan(
        latest_turn=latest,
        retire_user_turn_id=user_turn_id,
        active_turn=latest if is_start else None,
        generation=generation,
        observed_at=envelope.observed_at,
    )


def effective_activity_state(state: str, *, has_background_task: bool) -> str:
    """Resolve effective activity when an idle session awaits background work.

    Returns
    -------
    str
        ``"awaiting_background"`` when ``state == "idle"`` and a background
        task is active; otherwise the original validated state.

    Examples
    --------
    >>> effective_activity_state("idle", has_background_task=True)
    'awaiting_background'
    """
    if state == "idle" and has_background_task:
        return "awaiting_background"
    return state


def is_present_projection[Projection: cabc.Mapping[str, object]](
    projection: Projection | None,
) -> typ.TypeGuard[Projection]:
    """Admit a projection that exists and has not been removed.

    Returns
    -------
    TypeGuard[Projection]
        Whether current storage may use this projection for guarded enrichment.
    """
    return projection is not None and projection.get("removed") is not True


def is_stale_active_projection(
    projection: ProjectionEvidence | None,
    *,
    generation: int,
    expected_activity_event_id: int | None = None,
) -> bool:
    """Report whether a projection holds stale active state from an older generation.

    Returns
    -------
    bool
        ``True`` when the session is not removed, holds an active state from a
        different generation, and matches any supplied execution watermark.
    """
    if projection is None or projection.removed:
        return False
    if projection.state not in STALE_ACTIVE_STATES:
        return False
    if projection.evidence_generation == generation:
        return False
    if expected_activity_event_id is None:
        return True
    watermark = projection.activity_watermark
    return watermark is not None and watermark == expected_activity_event_id


def advances_execution_watermark(envelope: Envelope) -> bool:
    """Decide whether one event proves current execution evidence.

    ADR 004 records ``lastActivityEventId`` for known persisted observations
    and named turn transitions, while metadata and unknown observations
    preserve the earlier watermark. Turn events therefore qualify by identity
    alone; every other event qualifies only when it carries an attached
    persisted session whose state is not ``unknown``.

    For example, a turn start without a user-turn identity does not qualify,
    and an attached metadata ``running`` session does not qualify either.

    Returns
    -------
    bool
        Whether this event should advance the session execution watermark.
    """
    if envelope.type in {"turn.started", "turn.finished"}:
        return envelope.session_id is not None and envelope.user_turn_id is not None
    observed = envelope.session
    return (
        observed is not None
        and observed.source == "persisted"
        and observed.state != "unknown"
    )


def preserve_observer_metadata(
    envelope: Envelope, previous: dict[str, object]
) -> Envelope:
    """Keep current metadata while a targeted read supplies only runtime facts.

    Returns
    -------
    Envelope
        Synced runtime evidence with the latest committed metadata fields.

    Raises
    ------
    ValueError
        If the targeted envelope lacks a synced observation.
    """
    observed = envelope.session
    if observed is None or observed.freshness != "synced":
        raise ValueError
    machine_id = previous.get("machineId")
    title = previous.get("title")
    archived = previous.get("archived")
    preserved = msgspec.structs.replace(
        observed,
        machine_id=machine_id if isinstance(machine_id, str) else observed.machine_id,
        title=title if isinstance(title, str) else observed.title,
        archived=archived if isinstance(archived, bool) else observed.archived,
    )
    return msgspec.structs.replace(envelope, session=preserved)
