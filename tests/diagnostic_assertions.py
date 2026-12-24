"""Assert the bounded diagnostic warning contract recorded in ADR 0011."""

import re
import typing as typ

from diagnostic_patterns import (
    BACKGROUND_PROBE_FAILURE,
    CAPACITY_SUPPRESSED,
    GITHUB_APP_EVENTS,
    GITHUB_APP_MAX_ELAPSED_MS,
    GITHUB_APP_TIMING,
    NATIVE_SWEEP_FAILURE,
    WARNING_PATTERNS,
)

from ishiban.background_policy import MAX_LIVE_STATUS_PROBES

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import logging

    import pytest


def drain() -> None:
    """Wait for queued Femtologging records to reach the ``caplog`` bridge.

    Ishiban emits diagnostics on a shared dispatch worker, so a test must flush
    the root logger before reading ``caplog``. Call this once, after the code
    under test and before any direct ``caplog`` read such as ``caplog.text``.
    :func:`assert_warning_contract` already drains, so a test that only uses it
    needs no separate call.

    Examples
    --------
    >>> drain()  # after exercising the code under test
    """
    from ishiban import diagnostics

    diagnostics.get_logger("root").flush_handlers()


LOGGER_PREFIX = "ishiban."
# The embedded command fixture logs its own IPC parse traceback for malformed
# fixture input. That diagnostic belongs to the test tool, not the product
# contract, so traceback checks cover every other captured logger.
FIXTURE_LOGGER_PREFIXES = ("cmd_mox.",)

ALLOWED_WARNINGS: dict[str, frozenset[str]] = {
    "ishiban.observer_diagnostics": frozenset({
        "Observer diagnostic health unavailable; continuing.",
    }),
    "ishiban.cached_lody_reads": frozenset({
        "Lody metadata unavailable category=capacity",
        "Lody metadata unavailable category=deadline",
        "Lody metadata unavailable category=protocol",
        "Lody metadata unavailable category=cli",
    }),
    "ishiban.session_show": frozenset({
        "Lody metadata unavailable category=negative",
    }),
    "ishiban.session_recency_api": frozenset({
        "Session recency unavailable category=storage",
    }),
    "ishiban.pull_request_details": frozenset({
        "PR titles unavailable category=deadline",
        "PR titles unavailable category=protocol",
        "PR titles unavailable category=cli",
        "PR titles unavailable category=auth",
        "PR titles unavailable category=not_installed",
        "PR titles unavailable category=rate_limited",
        "PR titles unavailable category=http",
        "PR titles incomplete category=partial",
    }),
    "ishiban.github_pr": frozenset({
        "GitHub PR lookup unavailable category=deadline",
        "GitHub PR lookup unavailable category=protocol",
        "GitHub PR lookup unavailable category=cli",
        "GitHub PR lookup unavailable category=auth",
        "GitHub PR lookup unavailable category=not_installed",
        "GitHub PR lookup unavailable category=rate_limited",
        "GitHub PR lookup unavailable category=http",
        "GitHub PR lookup incomplete category=partial",
    }),
    "ishiban.collector": frozenset({
        "PR target default branch unavailable category=fallback",
        "Shared default branches unavailable category=storage",
        "Shared default branches not saved category=storage",
    }),
    "ishiban.inspector_api": frozenset({
        "PR target defaults unavailable category=storage",
    }),
    "ishiban.background_tasks": frozenset({
        "Background probe unavailable source=automation category=unavailable",
    }),
    "ishiban.background_state": frozenset({
        "Background source unavailable category=automation",
        "Background source unavailable category=schedule",
    }),
    "ishiban.background_schedule": frozenset({
        "Background schedule checkpoint discarded category=catalogue_changed",
        "Background schedule scan reset category=scan_changed",
        "Background schedule scan discarded category=capacity",
    }),
    "ishiban.live_background_probe": frozenset(),
    "ishiban.storage.remote_cache": frozenset({
        "Remote cache reset category=storage",
    }),
    "ishiban.storage.remote_cache_roadmaps": frozenset({
        "Roadmap export not saved reason=access",
    }),
    "ishiban.studio_roadmap": frozenset({
        "Studio roadmap read unavailable category=deadline",
        "Studio roadmap read unavailable category=protocol",
        "Studio roadmap read unavailable category=auth",
        "Studio roadmap read unavailable category=not_installed",
        "Studio roadmap read unavailable category=rate_limited",
        "Studio roadmap read unavailable category=http",
        "Studio roadmap read unavailable category=storage",
        "Studio roadmap read unavailable category=os",
    }),
    "ishiban.roadmap_prompt_api": frozenset({
        "Roadmap prompt request rejected category=conflict",
        "Roadmap prompt request rejected category=storage",
    }),
    "ishiban.studio_service": frozenset({
        "Studio GitHub sync unavailable category=deadline",
        "Studio GitHub sync unavailable category=protocol",
        "Studio GitHub sync unavailable category=auth",
        "Studio GitHub sync unavailable category=not_installed",
        "Studio GitHub sync unavailable category=rate_limited",
        "Studio GitHub sync unavailable category=http",
        "Studio GitHub sync unavailable category=storage",
        "Studio GitHub sync unavailable category=partial",
        "Studio GitHub sync unavailable category=unexpected",
        "Studio Lody catalogue unavailable category=deadline",
        "Studio Lody catalogue unavailable category=protocol",
        "Studio Lody catalogue unavailable category=cli",
        "Studio Lody catalogue unavailable category=storage",
        "Studio Lody catalogue unavailable category=unexpected",
    }),
}


def _require(*, condition: bool, message: str) -> None:
    """Raise an assertion error when a diagnostic contract check fails.

    Parameters
    ----------
    condition : bool
        The contract check that must hold.
    message : str
        Explanation of the failed check.

    Raises
    ------
    AssertionError
        If ``condition`` is false.
    """
    if not condition:
        raise AssertionError(message)


def contract_records(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.LogRecord]:
    """Return every captured record emitted by an Ishiban module logger.

    Returns
    -------
    list of logging.LogRecord
        Records in capture order whose logger name starts with ``ishiban.``.
    """
    return [
        record for record in caplog.records if record.name.startswith(LOGGER_PREFIX)
    ]


def is_allowed_warning(logger_name: str, message: str) -> bool:
    """Return whether one logger and message pair is in the ADR 0011 allowlist.

    For example, the capacity suppressed form is allowed only for the shared
    cached-read owner.

    Returns
    -------
    bool
        Whether the owning logger may emit this exact message.
    """
    if message in ALLOWED_WARNINGS.get(logger_name, frozenset()):
        return True
    if logger_name == "ishiban.github_app_transport":
        matched = GITHUB_APP_TIMING.fullmatch(message)
        if matched is None:
            return GITHUB_APP_EVENTS.fullmatch(message) is not None
        return int(matched["elapsed"]) <= GITHUB_APP_MAX_ELAPSED_MS
    if _is_background_warning(logger_name, message):
        return True
    if _matches_warning_pattern(logger_name, message):
        return True
    return (
        logger_name == "ishiban.cached_lody_reads"
        and CAPACITY_SUPPRESSED.fullmatch(message) is not None
    )


def _matches_warning_pattern(logger_name: str, message: str) -> bool:
    """Check variable fields in observer and owner-read warnings.

    Returns
    -------
    bool
        Whether the owner and message match an allowed warning pattern.
    """
    patterns = WARNING_PATTERNS.get(logger_name, ())
    return any(pattern.fullmatch(message) for pattern in patterns)


def _is_background_warning(logger_name: str, message: str) -> bool:
    """Check fixed probe labels and the 64-member sweep count bound.

    Returns
    -------
    bool
        Whether the background warning uses an allowed bounded form.
    """
    if logger_name in {
        "ishiban.background_tasks",
        "ishiban.background_schedule",
        "ishiban.live_background_probe",
    } and BACKGROUND_PROBE_FAILURE.fullmatch(message):
        return True
    if logger_name != "ishiban.live_background_probe":
        return False
    sweep = NATIVE_SWEEP_FAILURE.fullmatch(message)
    return sweep is not None and int(sweep["count"]) <= MAX_LIVE_STATUS_PROBES


def _assert_record_safety(records: cabc.Sequence[logging.LogRecord]) -> None:
    """Reject tracebacks and stacks in captured product records."""
    for record in records:
        if record.name.startswith(FIXTURE_LOGGER_PREFIXES):
            continue
        _require(
            condition=record.exc_info is None,
            message="Captured records must not carry a traceback.",
        )
        _require(
            condition=record.stack_info is None,
            message="Captured records must not carry stack information.",
        )


def _assert_no_private_sentinels(
    records: cabc.Sequence[logging.LogRecord], secrets: cabc.Iterable[str]
) -> None:
    """Reject private sentinels in message text and retained arguments."""
    for secret in secrets:
        for record in records:
            _require(
                condition=secret not in record.getMessage(),
                message="A captured message must not expose private data.",
            )
            _require(
                condition=secret not in repr(record.args),
                message="A captured argument must not retain private data.",
            )


def assert_warning_contract(
    caplog: pytest.LogCaptureFixture,
    expected: cabc.Sequence[tuple[str, str]],
    *,
    secrets: cabc.Iterable[str] = (),
) -> None:
    """Assert the complete warning sequence and every redaction rule.

    For example, one rejected session-show load emits exactly one ``protocol``
    category and never the requested identity.

    Parameters
    ----------
    caplog : pytest.LogCaptureFixture
        Capture fixture holding the records produced by the code under test.
    expected : sequence of tuple of str
        The exact ordered ``(logger name, message)`` pairs the contract allows.
    secrets : iterable of str, default empty
        Private sentinels that must not appear in a message or logging
        argument.
    """
    drain()
    records = contract_records(caplog)
    observed = [(record.name, _normalized_warning(record)) for record in records]
    _require(
        condition=observed == list(expected),
        message=(
            "Diagnostics must match the exact allowlisted logger and message sequence."
        ),
    )
    for record in records:
        message = record.getMessage()
        _require(
            condition=is_allowed_warning(record.name, message),
            message=f"Unlisted diagnostic from {record.name}: {message}",
        )
    _assert_record_safety(caplog.records)
    _assert_no_private_sentinels(caplog.records, secrets)


def _normalized_warning(record: logging.LogRecord) -> str:
    """Normalize only a validated, capped GraphQL timing measurement.

    Returns
    -------
    str
        Exact message, or one with a bounded elapsed-time placeholder.
    """
    message = record.getMessage()
    if record.name != "ishiban.github_app_transport":
        return message
    if not is_allowed_warning(record.name, message):
        return message
    return re.sub(r"elapsed_ms=[0-9]+\Z", "elapsed_ms=<bounded>", message)
