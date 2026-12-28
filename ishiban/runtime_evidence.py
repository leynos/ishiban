"""Choose typed runtime evidence transitions before JSON projection encoding.

This module holds the pure rules that decide how Lody runtime evidence changes
a stored projection. Ordinary observer events and the stale-active reconciler
share it, so a transition is decided once from typed values rather than
re-derived from JSON at each call site.

Two rules serve stale-active reconciliation directly.
``is_stale_active_projection`` decides whether a stored projection is still an
earlier-generation active state that a targeted re-read may replace.
``reconcile_targeted_evidence`` merges a targeted observation with the stored
projection: it keeps the latest committed machine, title and archive facts, and
returns ``None`` when a missing latest turn would otherwise erase a proven
failed outcome. ``stale_active_reconciler`` and the guarded store write apply
these rules; they never branch on raw projection keys themselves.
"""

import dataclasses

import msgspec

from ishiban.domain import Envelope, ObservedSession, Turn

# Bump this version when a previously final unknown answer needs a new read.
SETTLED_RULE = 2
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
    latest_turn_user_id: str | None = None


def reconcile_targeted_evidence(
    previous: TargetedProjectionEvidence, observed: ObservedSession
) -> ObservedSession | None:
    """Keep newer metadata and refuse to erase a proven failed turn.

    A stored failed turn survives when the observed read omits the turn
    entirely, or when it reports the same turn identity as ``unknown``. An
    ``unknown`` observation of the same turn carries no new outcome, so it must
    not replace a recorded failure. A different turn identity is accepted as a
    genuinely newer outcome.

    Returns
    -------
    ObservedSession or None
        A safe persisted observation, or ``None`` when it would erase failure.
    """
    if previous.latest_turn_state == "failed":
        if observed.latest_turn is None:
            return None
        if (
            observed.latest_turn.state == "unknown"
            and observed.latest_turn.user_turn_id == previous.latest_turn_user_id
        ):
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
class ExecutionFacts:
    """Typed execution facts that determine whether checked recency is stale.

    For example, a changed state, latest turn, or active-turn sequence makes a
    previously confirmed recency projection provisional; identical execution
    preserves the confirmation.
    """

    state: str | None
    latest_turn: Turn | None
    active_turns: tuple[Turn, ...]
    has_malformed_turn_facts: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class MetadataObservation:
    """Preserve prior runtime evidence and advance metadata provenance only."""

    generation: int


@dataclasses.dataclass(frozen=True, slots=True)
class RecencyUpdate:
    """Confirmed family recency tied to one unchanged execution watermark."""

    session_id: str
    latest_history_at: str | None
    expected_activity_event_id: int
    generation: int
    message_at: float | None = None
    expected_enrichment_fence_id: int | None = None
    expected_stored_message_time_null: bool | None = None
    expected_message_evidence_revision: int | None = None


type ObservationPlan = PersistedObservation | MetadataObservation


@dataclasses.dataclass(frozen=True, slots=True)
class TurnPlan:
    """Set the latest turn, retire its prior versions, and optionally reopen."""

    latest_turn: Turn
    retire_user_turn_id: str
    active_turn: Turn | None
    generation: int
    observed_at: int


def quiet_activity_invalidates_recency(
    previous: ExecutionFacts, current: ExecutionFacts
) -> bool:
    """Decide whether quiet activity makes checked family recency provisional.

    For example, a quiet write that resolves unknown activity or changes its
    latest turn advances the execution watermark and clears ``recencyChecked``;
    re-observing identical execution leaves the check intact. The same execution
    comparison decides whether an unknown observation advances its private
    enrichment fence.

    Returns
    -------
    bool
        Whether the quiet activity write changes execution evidence.
    """
    return any((
        previous.state != current.state,
        previous.latest_turn != current.latest_turn,
        previous.active_turns != current.active_turns,
        previous.has_malformed_turn_facts != current.has_malformed_turn_facts,
    ))


def resolved_state(observed: ObservedSession) -> str:
    """Name the state that one observation supports.

    Lody can answer ``unknown`` for a session that no machine holds open, and
    still report how its last turn ended. A synced, persisted answer whose last
    turn completed, with no turn in progress, therefore counts as idle. A
    failed or cancelled turn does not. The journal keeps Lody's own answer; only
    the facts derived from it use this state.

    Returns
    -------
    str
        For example, ``"idle"`` for an unknown session with a completed turn.
    """
    match observed:
        case ObservedSession(
            state="unknown",
            source="persisted",
            freshness="synced",
            latest_turn=Turn(state="completed"),
            active_turns=[],
        ):
            return "idle"
        case _:
            return observed.state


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
        state=resolved_state(observed),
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
    persisted session whose resolved state is not ``unknown``.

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
        and resolved_state(observed) != "unknown"
    )
