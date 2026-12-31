"""Validated domain records exchanged between the observer, storage and policy.

Adapters translate wire data into these values. Pure policy consumes the
validated facts without storage, network or framework effects.
"""

import dataclasses as dc
import typing as typ

import msgspec as ms

if typ.TYPE_CHECKING:
    import collections.abc as cabc

SESSION_STATES = frozenset({
    "idle",
    "pending",
    "running",
    "waiting",
    "awaiting_background",
    "unknown",
})
TURN_STATES = frozenset({
    "pending",
    "running",
    "unknown",
    "completed",
    "failed",
    "canceled",
})
TASK_STATUSES: frozenset[str] = frozenset({"blocked", "prioritized"})
type TaskStatus = typ.Literal["blocked", "prioritized"]


class Turn(ms.Struct, frozen=True, rename="camel"):
    """Describe the latest known state for one stable user-turn identity."""

    user_turn_id: str
    state: str
    assistant_turn_id: str | None = None
    duration_ms: int | None = None
    error: str | None = None


class ObservedSession(ms.Struct, rename="camel"):
    """Represent one bounded session projection from the Lody observer."""

    session_id: str
    machine_id: str = ""
    title: str = ""
    archived: bool = False
    state: str = "unknown"
    source: str = "metadata"
    freshness: str = "unavailable"
    latest_turn: Turn | None = None
    active_turns: list[Turn] = ms.field(default_factory=list)


def is_persisted_activity(
    session: ObservedSession,
    session_id: str,
    *,
    allow_unknown: bool = False,
) -> bool:
    """Accept only matching, persisted activity with known protocol vocabularies.

    For example, an ``unknown`` state or metadata-only projection is not
    evidence that a session is active, though stale-active reconciliation may
    opt into persisted ``unknown`` observations to clear stale running turns.

    Returns
    -------
    bool
        Whether the observation is persisted activity for the requested session.
    """
    if session.session_id != session_id or session.source != "persisted":
        return False
    if session.state not in SESSION_STATES:
        return False
    if not allow_unknown and session.state == "unknown":
        return False
    if session.freshness not in {"synced", "unavailable"}:
        return False
    return _has_valid_turns(session)


def _has_valid_turns(session: ObservedSession) -> bool:
    """Validate supplied turns; for example, metadata may omit every turn.

    Returns
    -------
    bool
        Whether every supplied turn has a known state and identity.
    """
    turns = [*session.active_turns]
    if session.latest_turn is not None:
        turns.append(session.latest_turn)
    return all(turn.state in TURN_STATES and bool(turn.user_turn_id) for turn in turns)


class Envelope(ms.Struct, rename="camel"):
    """Represent one validated version-one event from the observation stream."""

    version: int
    stream_id: str
    sequence: int
    observed_at: int
    workspace_id: str
    type: str
    session_id: str | None = None
    session: ObservedSession | None = None
    user_turn_id: str | None = None
    assistant_turn_id: str | None = None
    outcome: str | None = None
    duration_ms: int | None = None
    error: str | None = None


class PullRequest(ms.Struct, rename="camel"):
    """Describe a pull request associated with a session catalogue record."""

    url: str
    status: str
    title: str | None = None
    base_ref_name: str | None = None
    default_branch_name: str | None = None
    has_coderabbit_review: bool = False


@dc.dataclass(frozen=True, slots=True)
class CatalogueFacts:
    """Describe the catalogue facts consumed by enrichment selection.

    Adapters translate Lody wire rows into these values so candidate selection
    and family resolution never depend on protocol structs. For example,
    ``catalogue_idle`` is true only when the catalogue explicitly reports an
    idle session.
    """

    session_id: str
    is_archived: bool
    last_message_at: float | None
    catalogue_idle: bool
    parent_session_id: str | None = None


@dc.dataclass(frozen=True, slots=True)
class ConfirmedIdleFacts:
    """Describe persisted status facts used to confirm an orphaned turn is stale.

    Adapters translate decoded status frames into this value before
    ``classify_confirmed_idle`` runs, so policy does not depend on transport
    types. For example, a persisted idle status still carrying an active turn
    disproves an orphaned active projection only when no turn remains.
    """

    persisted_state: str | None
    has_active_turn: bool


type ProbeFailureCategory = typ.Literal["deadline", "protocol", "cli", "unavailable"]


@dc.dataclass(frozen=True, slots=True)
class IdleStatusOutcome:
    """Describe one confirmed-idle status answer or fixed failure category.

    ``is_idle`` is set only when a matching successful status response was
    decoded; otherwise ``failure_category`` names why the probe could not
    confirm idleness. Adapters return this domain value so policy never depends
    on transport types.
    """

    is_idle: bool | None = None
    failure_category: ProbeFailureCategory | None = None


type IdleStatusReader = cabc.Callable[[str], cabc.Awaitable[IdleStatusOutcome]]


@dc.dataclass(frozen=True, slots=True)
class PullRequestStackFacts:
    """Describe domain stack and merge facts for one pull request.

    For example, a dependent PR whose base ref matches a same-repository
    prerequisite's head ref forms a stack edge; a fork never does. Adapters
    translate provider-specific fields into these values before domain policy
    reads them.
    """

    repository: str | None = None
    base_ref_name: str | None = None
    head_ref_name: str | None = None
    is_same_repository: bool | None = None
    merged_at_epoch: float | None = None


def retain_pull_request_facts(
    current: PullRequest, previous: PullRequest | None
) -> PullRequest:
    """Restore branch facts omitted by a catalogue refresh.

    For example, a terminal PR whose base and default were persisted keeps
    them when a later refresh supplies only its lifecycle status. Facts from a
    different PR URL are never inherited.

    Returns
    -------
    PullRequest
        Current facts with missing base or default fields restored.
    """
    if previous is None or previous.url != current.url:
        return current
    return ms.structs.replace(
        current,
        base_ref_name=current.base_ref_name or previous.base_ref_name,
        default_branch_name=(
            current.default_branch_name or previous.default_branch_name
        ),
    )


def merge_pull_request_facts(
    url: str,
    catalogue_status: str,
    cached: PullRequest | None,
    default_branch_name: str | None,
) -> PullRequest:
    """Combine a catalogue lifecycle status with cached GitHub facts.

    A terminal catalogue status supersedes a cached active status while
    preserving a known title; a freshly supplied repository default branch
    replaces a stale cached value for active and terminal PRs without
    discarding cached metadata. For example, a merged catalogue transition
    keeps the cached PR title while adopting the new status and the refreshed
    default branch.

    Returns
    -------
    PullRequest
        The catalogue status overlaid onto the best available cached facts.
    """
    if cached is None:
        return PullRequest(
            url=url,
            status=catalogue_status,
            default_branch_name=default_branch_name,
        )
    if catalogue_status in {"merged", "closed"}:
        return ms.structs.replace(
            cached,
            status=catalogue_status,
            default_branch_name=default_branch_name or cached.default_branch_name,
        )
    if default_branch_name is not None:
        return ms.structs.replace(cached, default_branch_name=default_branch_name)
    return cached


class CatalogueEntry(ms.Struct, rename="camel"):
    """Represent the latest read-only catalogue enrichment for one session."""

    session_id: str
    machine_id: str
    title: str
    archived: bool
    repo_full_name: str | None
    branch_name: str | None
    pull_requests: list[PullRequest]
    stage: str
    stage_reason: str
    parent_session_id: str | None = None
    created_at: str | None = None
    last_message_at: float | None = None
    primary_pr_url: str | None = None
    primary_pr_base_ref: str | None = None
    primary_pr_default_branch: str | None = None
    has_non_default_pr_target: bool = False
    has_coderabbit_review: bool = False
    has_background_task: bool = False
    background_task_sources: list[str] = ms.field(default_factory=list)
    agent_config_id: str | None = None
    latest_user_msg_id: str | None = None

    def __post_init__(self) -> None:
        """Reject contradictory background evidence before it reaches storage.

        Raises
        ------
        ValueError
            If the summary flag disagrees with the source list.
        """
        if self.has_background_task != bool(self.background_task_sources):
            message = "Background task flag must match its source list."
            raise ValueError(message)


@dc.dataclass(frozen=True, slots=True)
class ExecutionBasis:
    """Bind a read to one public identity and both execution revisions."""

    session_id: str
    activity_event_id: int
    enrichment_fence_id: int


@dc.dataclass(frozen=True, slots=True)
class NativeUpdate:
    """Pair native membership with the execution that was probed."""

    entry: CatalogueEntry
    basis: ExecutionBasis | None


@dc.dataclass(frozen=True, slots=True)
class NativeCommit:
    """Distinguish an accepted unchanged row from a rejected native probe."""

    entry: CatalogueEntry
    changed: bool


def uses_default_branch_fallback(entries: cabc.Iterable[CatalogueEntry]) -> bool:
    """Report whether any entry classified a base ref without a default branch.

    Returns
    -------
    bool
        ``True`` when at least one primary base ref fell back to ``main``.
    """
    return any(
        entry.primary_pr_base_ref is not None
        and entry.primary_pr_default_branch is None
        for entry in entries
    )


class AgentDetails(ms.Struct, rename="camel"):
    """Expose only agent type and configuration identity and label."""

    agent_type: str | None = None
    configuration_id: str | None = None
    configuration_name: str | None = None


class ConfigurationLabel(typ.NamedTuple):
    """What one agent configuration is called and which agent it runs."""

    name: str
    agent_type: str | None = None


@dc.dataclass(frozen=True, slots=True)
class SessionShowMetadata:
    """Retain verified recency and labels without private session payloads."""

    session_id: str
    agent_type: str | None
    agent_config_id: str | None
    latest_history_at: str | None


class StorageUnavailableError(Exception):
    """The requested session evidence is temporarily unavailable."""


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SessionProjection:
    """Describe one owner and its independent evidence revisions."""

    session_id: str
    state: str | None
    removed: bool
    basis: ExecutionBasis | None
    activity_revision: int
    enrichment_revision: int
    event_revision: int
    message_revision: int
    machine_id: str = dc.field(default="", repr=False)
    title: str = dc.field(default="", repr=False)
    archived: bool = False
    last_evidence_generation: int | None = None
    agent_config_id: str | None = dc.field(default=None, repr=False)


def retain_activity(
    previous: SessionProjection, observed: ObservedSession
) -> SessionProjection:
    """Accept activity without replacing catalogue facts or durable revisions.

    Returns
    -------
    SessionProjection
        For example, a live title cannot override the catalogue title.
    """
    return dc.replace(previous, state=observed.state)


def needs_activity(state: object) -> bool:
    """Admit only an explicitly unresolved activity state.

    Returns
    -------
    bool
        For example, missing state and known idle activity are both ineligible.
    """
    return state == "unknown"
