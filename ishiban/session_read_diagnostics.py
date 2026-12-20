"""Emit fixed owner-read diagnostics with pseudonymous correlation tags.

Keep the established serve logger name for operator filters and warning
allowlists. Errors contribute only their class or a fixed failure category.
"""

import functools
import logging
import typing as typ

from ishiban.diagnostics import identity_tag

if typ.TYPE_CHECKING:
    from ishiban.domain import ProbeFailureCategory
    from ishiban.session_registry import ExternalSessionRef

LOGGER = logging.getLogger("ishiban.session_reads")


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
        "session_binding.owner", "batch_activity.projection", "session_activity"
    ],
    workspace: str,
    session_id: str,
    error: Exception,
) -> None:
    """Report a storage fault when only the public member identity is known."""
    LOGGER.warning(
        "operation=%s category=storage error=%.64s workspace_tag=%s session_tag=%s",
        operation,
        _storage_fault_name(error),
        identity_tag(workspace),
        identity_tag(session_id),
    )


binding_failure = functools.partial(_member_storage_failure, "session_binding.owner")
activity_failure = functools.partial(_member_storage_failure, "session_activity")
batch_projection_failure = functools.partial(
    _member_storage_failure, "batch_activity.projection"
)


def storage_failure(owner: ExternalSessionRef, error: Exception) -> None:
    """Report a failed generation or evidence check without SQL parameters."""
    LOGGER.warning(
        "operation=session_read category=storage error=%.64s %s",
        _storage_fault_name(error),
        _tags(owner),
    )


def skipped(
    owner: ExternalSessionRef,
    reason: typ.Literal[
        "provider_unavailable",
        "unsupported",
        "missing_generation",
        "invalid_payload",
        "generation",
        "evidence",
    ],
) -> None:
    """Explain skipped reads and stale results, for example after a reconnect."""
    category = (
        f"stale reason={reason}" if reason in {"generation", "evidence"} else reason
    )
    LOGGER.debug("operation=session_read category=%s %s", category, _tags(owner))


def provider_failure(
    owner: ExternalSessionRef,
    category: ProbeFailureCategory,
    *,
    timeout: float | None = None,
) -> None:
    """Report the failure and any elapsed deadline without the provider payload."""
    detail = f" timeout={timeout:g}" if timeout is not None else ""
    LOGGER.warning(
        "operation=session_read category=%s%s %s", category, detail, _tags(owner)
    )
