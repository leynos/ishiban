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
from ishiban.history_time import valid_history_time

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ProbeFailureCategory
    from ishiban.session_registry import ExternalSessionRef

type SweepSkip = typ.Literal["provider_unavailable", "missing_generation"]
type ReadReason = (
    SweepSkip
    | typ.Literal[
        "unsupported", "invalid_payload", "generation", "evidence", "deadline"
    ]
)


class ReadStatus(enum.StrEnum):
    """Keep verified absence separate from failures and partial evidence."""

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


def verified[T](value: T | None, external_id: str) -> T | None:
    """Contain provider failures within the affected member.

    Returns
    -------
    T or None
        For example, discard a response for a different upstream session.
    """
    if isinstance(value, ObservedSession) and not is_persisted_activity(
        value, external_id
    ):
        return None
    if isinstance(value, SessionShowMetadata):
        if value.session_id != external_id:
            return None
        timestamp = value.latest_history_at
        if timestamp is not None and valid_history_time(timestamp) is None:
            return None
    return value


def classify(value: object) -> ReadStatus:
    """Classify successful responses without dropping partial facts.

    Returns
    -------
    ReadStatus
        For example, an empty history remains a successful recency read.
    """
    if isinstance(value, SessionShowMetadata) and value.latest_history_at is None:
        return ReadStatus.EMPTY
    if isinstance(value, AgentDetails):
        if value.configuration_id and not value.configuration_name:
            return ReadStatus.PARTIAL
        details = (value.agent_type, value.configuration_id, value.configuration_name)
        if not any(details):
            return ReadStatus.EMPTY
    return ReadStatus.AVAILABLE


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
