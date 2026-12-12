"""Assert the bounded diagnostic warning contract recorded in ADR 0011."""

import re
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import logging

    import pytest

LOGGER_PREFIX = "ishiban."
# The embedded command fixture logs its own IPC parse traceback for malformed
# fixture input. That diagnostic belongs to the test tool, not the product
# contract, so traceback checks cover every other captured logger.
FIXTURE_LOGGER_PREFIXES = ("cmd_mox.",)
CAPACITY_SUPPRESSED = re.compile(
    r"Lody metadata unavailable category=capacity suppressed=[1-9][0-9]*\Z"
)

ALLOWED_WARNINGS: dict[str, frozenset[str]] = {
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
    "ishiban.storage.remote_cache": frozenset({
        "Remote cache reset category=storage",
    }),
    "ishiban.studio_service": frozenset({
        "Studio GitHub sync unavailable category=deadline",
        "Studio GitHub sync unavailable category=protocol",
        "Studio GitHub sync unavailable category=auth",
        "Studio GitHub sync unavailable category=not_installed",
        "Studio GitHub sync unavailable category=rate_limited",
        "Studio GitHub sync unavailable category=http",
        "Studio GitHub sync unavailable category=storage",
        "Studio Lody catalogue unavailable category=deadline",
        "Studio Lody catalogue unavailable category=protocol",
        "Studio Lody catalogue unavailable category=cli",
        "Studio Lody catalogue unavailable category=storage",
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
    return (
        logger_name == "ishiban.cached_lody_reads"
        and CAPACITY_SUPPRESSED.fullmatch(message) is not None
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
    records = contract_records(caplog)
    observed = [(record.name, record.getMessage()) for record in records]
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
    for record in caplog.records:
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
    for secret in secrets:
        for record in caplog.records:
            _require(
                condition=secret not in record.getMessage(),
                message="A captured message must not expose private data.",
            )
            _require(
                condition=secret not in repr(record.args),
                message="A captured argument must not retain private data.",
            )
