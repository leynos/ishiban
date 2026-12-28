"""Verify and classify owner responses without storage or transport effects.

SessionReads uses these rules independently for each member of a batch. Empty
history and partial agent details are valid responses. Foreign identities and
unusable evidence never become activity or recency facts.
"""

import dataclasses as dc
import enum
import typing as typ

import msgspec

from ishiban.domain import (
    AgentDetails,
    ObservedSession,
    SessionShowMetadata,
    is_persisted_activity,
)
from ishiban.history_facts import SessionHistory, is_valid_history
from ishiban.history_time import valid_history_time

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ProbeFailureCategory
    from ishiban.history_facts import EvidenceLimit
    from ishiban.session_registry import ExternalSessionRef

type HistoryOutcome = typ.Literal[
    "session_history.cache_hit",
    "session_history.cache_miss",
    "session_history.cache_evicted",
    "session_history.stale",
]
type SweepSkip = typ.Literal["provider_unavailable", "missing_generation"]
type ReadReason = (
    SweepSkip
    | typ.Literal[
        "unsupported", "invalid_payload", "generation", "evidence", "deadline"
    ]
)


class PollDeclinedError(Exception):
    """A poll lost its reason to read while it waited for a permit."""


class ReadStatus(enum.StrEnum):
    """Keep verified absence separate from failures and partial evidence."""

    DECLINED = "declined"
    AVAILABLE = "available"
    EMPTY = "empty"
    MISSING = "missing"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    STALE = "stale"
    PARTIAL = "partial"


@dc.dataclass(frozen=True, slots=True)
class ReadSummary:
    """Describe a completed read to adapters without disclosing the result payload."""

    status: ReadStatus
    reason: ReadReason | None
    failure: ProbeFailureCategory | None


@dc.dataclass(frozen=True, slots=True)
class ReadResult[T]:
    """Retain the original watermark even after discarding a late response."""

    status: ReadStatus
    basis: int
    value: T | None = None
    generation: int | None = None
    failure_category: ProbeFailureCategory | None = None
    reason: ReadReason | None = None


@dc.dataclass(frozen=True, slots=True)
class PolledActivity:
    """Mark an activity read whose caller also accepts ``unknown``.

    For example, a poll stops asking once the provider says that it does not
    know. An on-demand read keeps the stricter rule, and never shows that.
    """

    session: ObservedSession


def _discard(*_values: object) -> None:
    """Leave an uninstrumented read independent of process logging."""


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadEvents:
    """Inject optional HTTP and collector reporting without publishing payloads."""

    binding_failure: cabc.Callable[[str, str, Exception], None] = _discard
    storage_failure: cabc.Callable[[ExternalSessionRef, Exception], None] = _discard
    finished: cabc.Callable[
        [ExternalSessionRef, ReadSummary, float],
        None,
    ] = _discard
    sweep_skipped: cabc.Callable[[str, SweepSkip], None] = _discard
    activity_skipped: cabc.Callable[[str, str, ReadStatus], None] = _discard
    history_failure: cabc.Callable[[str, str, Exception], None] = _discard
    history_outcome: cabc.Callable[[HistoryOutcome], None] = _discard
    evidence_failure: cabc.Callable[[str, str, Exception], None] = _discard
    evidence_limited: cabc.Callable[[EvidenceLimit], None] = _discard


def verified[T](value: T | None, external_id: str) -> T | None:
    """Contain provider failures within the affected member.

    Returns
    -------
    T or None
        For example, discard a response for a different upstream session.
    """
    match value:
        case ObservedSession():
            is_accepted = is_persisted_activity(value, external_id)
        case PolledActivity(session):
            is_accepted = is_persisted_activity(
                session, external_id, allow_unknown=True
            )
        case SessionHistory():
            is_accepted = is_valid_history(value, external_id)
        case SessionShowMetadata(session_id=session_id, latest_history_at=timestamp):
            is_accepted = session_id == external_id and (
                timestamp is None or valid_history_time(timestamp) is not None
            )
        case _:
            is_accepted = True
    return value if is_accepted else None


def classify(value: object) -> ReadStatus:
    """Classify successful responses without dropping partial facts.

    Returns
    -------
    ReadStatus
        For example, an empty history remains a successful recency read.
    """
    match value:
        case SessionShowMetadata(latest_history_at=None) | SessionHistory(entries=()):
            return ReadStatus.EMPTY
        case AgentDetails(configuration_id=identity, configuration_name=name):
            if identity and not name:
                return ReadStatus.PARTIAL
            if not any((value.agent_type, identity, name)):
                return ReadStatus.EMPTY
    return ReadStatus.AVAILABLE


def opened_activity(result: ReadResult[PolledActivity]) -> ReadResult[ObservedSession]:
    """Take the marker off a verified poll answer.

    Returns
    -------
    ReadResult[ObservedSession]
        For example, a failed read keeps its category and stays empty.
    """
    return ReadResult(
        result.status,
        result.basis,
        None if result.value is None else result.value.session,
        generation=result.generation,
        failure_category=result.failure_category,
        reason=result.reason,
    )


def public_activity(
    result: ReadResult[ObservedSession], session_id: str
) -> ReadResult[ObservedSession]:
    """Translate verified activity without altering its execution evidence.

    Returns
    -------
    ReadResult[ObservedSession]
        For example, two owners can return the same upstream ID and still
        project distinct public sessions. A rejected read stays empty.
    """
    if result.value is None:
        return result
    public = msgspec.structs.replace(result.value, session_id=session_id)
    return dc.replace(result, value=public)
