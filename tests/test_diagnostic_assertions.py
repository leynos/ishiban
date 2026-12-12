"""Prove the diagnostic helper rejects unlisted, private or traced records."""

import dataclasses as dc
import logging
import typing as typ

import pytest
from diagnostic_assertions import assert_warning_contract, is_allowed_warning

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import types

LOGGER_NAME = "ishiban.cached_lody_reads"
FOREIGN_LOGGER_NAME = "example.foreign"
CAPACITY_MESSAGE = "Lody metadata unavailable category=capacity"
UNLISTED_MESSAGE = "Lody metadata unavailable category=unlisted"
PRIVATE = "DO_NOT_LOG_HELPER_SENTINEL"


def _record(
    message: str,
    *,
    args: tuple[object, ...] = (),
    exc_info: (
        tuple[type[BaseException], BaseException, types.TracebackType | None] | None
    ) = None,
    name: str = LOGGER_NAME,
) -> logging.LogRecord:
    """Build one synthetic warning record for a negative control.

    Returns
    -------
    logging.LogRecord
        A record with the requested message, arguments and trace fields.
    """
    return logging.LogRecord(
        name=name,
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=args,
        exc_info=exc_info,
    )


_STACK_RECORD = _record(CAPACITY_MESSAGE)
_STACK_RECORD.stack_info = "stack"
_STACK_FOREIGN_RECORD = _record(CAPACITY_MESSAGE, name=FOREIGN_LOGGER_NAME)
_STACK_FOREIGN_RECORD.stack_info = "stack"


@dc.dataclass(frozen=True, slots=True)
class _BrokenCase:
    """Describe one contract violation and the check expected to reject it."""

    record: logging.LogRecord
    expected: cabc.Sequence[tuple[str, str]]
    secrets: tuple[str, ...]
    match: str


CASES = (
    _BrokenCase(
        _record(UNLISTED_MESSAGE),
        ((LOGGER_NAME, UNLISTED_MESSAGE),),
        (),
        "Unlisted diagnostic",
    ),
    _BrokenCase(
        _record(CAPACITY_MESSAGE, args=({"private": PRIVATE},)),
        ((LOGGER_NAME, CAPACITY_MESSAGE),),
        (PRIVATE,),
        "captured argument",
    ),
    _BrokenCase(
        _record(
            CAPACITY_MESSAGE,
            args=({"private": PRIVATE},),
            name=FOREIGN_LOGGER_NAME,
        ),
        (),
        (PRIVATE,),
        "captured argument",
    ),
    _BrokenCase(
        _record(CAPACITY_MESSAGE, exc_info=(ValueError, ValueError("boom"), None)),
        ((LOGGER_NAME, CAPACITY_MESSAGE),),
        (),
        "traceback",
    ),
    _BrokenCase(
        _record(
            CAPACITY_MESSAGE,
            exc_info=(ValueError, ValueError("boom"), None),
            name=FOREIGN_LOGGER_NAME,
        ),
        (),
        (),
        "traceback",
    ),
    _BrokenCase(
        _STACK_RECORD,
        ((LOGGER_NAME, CAPACITY_MESSAGE),),
        (),
        "stack information",
    ),
    _BrokenCase(
        _STACK_FOREIGN_RECORD,
        (),
        (),
        "stack information",
    ),
)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.match)
def test_helper_rejects_a_broken_contract(
    caplog: pytest.LogCaptureFixture, case: _BrokenCase
) -> None:
    """An unlisted, private or traced record fails the documented check."""
    caplog.records.append(case.record)
    with pytest.raises(AssertionError, match=case.match):
        assert_warning_contract(caplog, case.expected, secrets=case.secrets)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "operation=github_transport command_class=graphql deadline_class=45s "
            "outcome=partial elapsed_ms=60000",
            True,
        ),
        (
            "operation=github_transport command_class=graphql deadline_class=45s "
            "outcome=partial elapsed_ms=60001",
            False,
        ),
        (
            "operation=github_transport command_class=graphql deadline_class=45s "
            "outcome=ok elapsed_ms=1",
            False,
        ),
        (
            "operation=github_transport command_class=graphql deadline_class=45s "
            "outcome=cli elapsed_ms=1 private=session",
            False,
        ),
    ],
)
def test_transport_warning_contract_keeps_fixed_bounded_fields(
    message: str, expected: bool
) -> None:
    """Only non-success transport timing with bounded values enters warnings."""
    assert is_allowed_warning("ishiban.github_transport", message) is expected, (
        "The warning allowlist must exclude success, overbound time and identities."
    )
