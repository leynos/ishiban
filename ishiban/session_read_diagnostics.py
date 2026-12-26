"""Emit fixed owner-read diagnostics with pseudonymous correlation tags.

Keep the established serve logger name for operator filters and warning
allowlists. Errors contribute only their class or a fixed failure category.
"""

import functools
import logging
import typing as typ

from ishiban import diagnostics
from ishiban.diagnostics import identity_tag, record_read_outcome
from ishiban.session_read_results import ReadEvents, ReadStatus

if typ.TYPE_CHECKING:
    from ishiban.history_facts import EvidenceLimit
    from ishiban.session_read_results import ReadSummary, SweepSkip
    from ishiban.session_registry import ExternalSessionRef

LOGGER = logging.getLogger("ishiban.session_reads")
_MISSED_HISTORY_DEADLINE: typ.Final = (
    "session_history.unavailable",
    "session_history.deadline",
)


def _storage_fault_name(error: Exception) -> str:
    """Identify the database fault without exposing the SQL or its parameters.

    Returns
    -------
    str
        For example, a wrapped SQLite lock failure reports OperationalError.
    """
    return type(error.__cause__ or error).__name__


def _tags(owner: ExternalSessionRef) -> str:
    """Correlate read diagnostics without recording upstream identities.

    Returns
    -------
    str
        For example, two providers with the same session ID have distinct tags.
    """
    return (
        f"provider_tag={identity_tag(owner.provider_instance)} "
        f"workspace_tag={identity_tag(owner.upstream_workspace)} "
        f"session_tag={identity_tag(owner.external_id)}"
    )


def _member_storage_failure(
    operation: typ.Literal[
        "session_binding.owner",
        "batch_activity.projection",
        "session_activity",
        "agent.projection",
        "session_history",
        "turn_evidence",
    ],
    workspace: str,
    session_id: str,
    error: Exception,
) -> None:
    """Report a storage fault when only the public member identity is known."""
    match operation:
        case "session_binding.owner":
            record_read_outcome("session_read.unavailable")
        case "agent.projection":
            record_read_outcome("agent_projection.http_503")
        case "session_activity":
            record_read_outcome("session_activity.http_503")
        case "batch_activity.projection":
            record_read_outcome("batch_activity.failed_member")
        case "session_history":
            record_read_outcome("session_history.unavailable")
        case "turn_evidence":
            record_read_outcome("turn_evidence.unavailable")
    LOGGER.warning(
        "operation=%s category=storage error=%.64s workspace_tag=%s session_tag=%s",
        operation,
        _storage_fault_name(error),
        identity_tag(workspace),
        identity_tag(session_id),
    )


binding_failure = functools.partial(_member_storage_failure, "session_binding.owner")
activity_failure = functools.partial(_member_storage_failure, "session_activity")
agent_projection_failure = functools.partial(
    _member_storage_failure, "agent.projection"
)
batch_projection_failure = functools.partial(
    _member_storage_failure, "batch_activity.projection"
)


turn_evidence_failure = functools.partial(_member_storage_failure, "turn_evidence")


def _turn_evidence_limited(limit: EvidenceLimit) -> None:
    """Count a lookup that cannot decorate every requested message."""
    match limit:
        case "empty_scope":
            record_read_outcome("turn_evidence.empty_scope")
        case "oversize":
            record_read_outcome("turn_evidence.oversize")
        case "incomplete":
            record_read_outcome("turn_evidence.incomplete")
        case "ambiguous":
            record_read_outcome("turn_evidence.ambiguous")
    LOGGER.debug("operation=turn_evidence category=%s", limit)


def history_failure(workspace: str, session_id: str, error: Exception) -> None:
    """Report a missed history deadline or a failed selection check.

    For example, a read that never gets a slot reports ``category=deadline``.
    """
    if not isinstance(error, TimeoutError):
        _member_storage_failure("session_history", workspace, session_id, error)
        return
    for label in _MISSED_HISTORY_DEADLINE:
        record_read_outcome(label)
    LOGGER.warning(
        "operation=session_history category=deadline workspace_tag=%s session_tag=%s",
        identity_tag(workspace),
        identity_tag(session_id),
    )


def storage_failure(owner: ExternalSessionRef, error: Exception) -> None:
    """Report a failed generation or evidence check without SQL parameters."""
    record_read_outcome("session_read.unavailable")
    LOGGER.warning(
        "operation=session_read category=storage error=%.64s %s",
        _storage_fault_name(error),
        _tags(owner),
    )


def _count_result(summary: ReadSummary) -> None:
    """Count unavailable and stale results, including silent null responses."""
    match summary.status:
        case ReadStatus.STALE:
            record_read_outcome("session_read.stale")
        case ReadStatus.UNAVAILABLE:
            record_read_outcome("session_read.unavailable")
            if summary.reason == "deadline" or summary.failure == "deadline":
                record_read_outcome("session_read.deadline")
            elif summary.reason == "provider_unavailable":
                record_read_outcome("session_read.provider_unavailable")


def _finished(
    owner: ExternalSessionRef,
    summary: ReadSummary,
    timeout: float,
) -> None:
    """Report a fixed reason for a completed read without receiving the payload."""
    _count_result(summary)
    reason, failure = summary.reason, summary.failure
    if failure is not None:
        LOGGER.warning("operation=session_read category=%s %s", failure, _tags(owner))
    elif reason == "deadline":
        LOGGER.warning(
            "operation=session_read category=deadline timeout=%g %s",
            timeout,
            _tags(owner),
        )
    elif reason is not None:
        category = (
            f"stale reason={reason}" if reason in {"generation", "evidence"} else reason
        )
        LOGGER.debug("operation=session_read category=%s %s", category, _tags(owner))


def _sweep_skipped(provider: str, reason: SweepSkip) -> None:
    """Explain a skipped peer before a sweep scope was available."""
    record_read_outcome(
        "provider_sweep.provider_unavailable"
        if reason == "provider_unavailable"
        else "provider_sweep.missing_generation"
    )
    diagnostics.get_logger(diagnostics.COLLECTOR).debug(
        f"operation=provider_sweep category={reason} "
        f"provider_tag={identity_tag(provider)}"
    )


def _activity_skipped(provider: str, session_id: str, status: ReadStatus) -> None:
    """Explain why a peer activity result could not produce a commit."""
    diagnostics.get_logger(diagnostics.COLLECTOR).debug(
        f"operation=provider_activity category={status.value} "
        f"provider_tag={identity_tag(provider)} session_tag={identity_tag(session_id)}"
    )


READ_EVENTS = ReadEvents(
    binding_failure=binding_failure,
    storage_failure=storage_failure,
    finished=_finished,
    sweep_skipped=_sweep_skipped,
    activity_skipped=_activity_skipped,
    history_failure=history_failure,
    history_outcome=record_read_outcome,
    evidence_failure=turn_evidence_failure,
    evidence_limited=_turn_evidence_limited,
)
