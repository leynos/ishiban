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


_TRANSPORT_PREFIX = (
    "operation=github_transport command_class=graphql deadline_class=45s"
)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            f"{_TRANSPORT_PREFIX} outcome=partial elapsed_ms=60000",
            True,
        ),
        (
            f"{_TRANSPORT_PREFIX} outcome=partial elapsed_ms=60001",
            False,
        ),
        (
            f"{_TRANSPORT_PREFIX} outcome=ok elapsed_ms=1",
            False,
        ),
        (
            f"{_TRANSPORT_PREFIX} outcome=http elapsed_ms=1 private=session",
            False,
        ),
    ],
)
def test_transport_warning_contract_keeps_fixed_bounded_fields(
    message: str, *, expected: bool
) -> None:
    """Only non-success transport timing with bounded values enters warnings."""
    assert is_allowed_warning("ishiban.github_app_transport", message) is expected, (
        "The warning allowlist must exclude success, overbound time and identities."
    )


@pytest.mark.parametrize(
    ("logger_name", "message", "expected"),
    [
        (
            "ishiban.observer_backoff",
            "Lody refused the observer; reconnecting in 60 s.",
            True,
        ),
        (
            "ishiban.observer_backoff",
            "Lody refused the observer; reconnecting in 0 s.",
            False,
        ),
        (
            "ishiban.observer_diagnostics",
            (
                "Lody observer error: Streams sync failed: server_error; "
                "still following the observer."
            ),
            True,
        ),
        (
            "ishiban.observer_diagnostics",
            "Observer diagnostic health unavailable; continuing.",
            True,
        ),
        (
            "ishiban.observer_diagnostics",
            "Observer diagnostic health unavailable; retrying.",
            False,
        ),
        (
            # The owner matters: another logger may not borrow the form.
            "ishiban.collector",
            "Lody refused the observer; reconnecting in 60 s.",
            False,
        ),
        (
            # A suffix-only lookalike must not bypass the prefix.
            "ishiban.observer_diagnostics",
            "not a Lody record; still following the observer.",
            False,
        ),
        (
            # The 200-character headline bound is part of the accepted form.
            "ishiban.observer_diagnostics",
            "Lody observer error: " + "x" * 201 + "; still following the observer.",
            False,
        ),
    ],
)
def test_observer_warnings_stay_within_their_owners(
    logger_name: str, message: str, *, expected: bool
) -> None:
    """Only the observer owners may emit the observer warning forms."""
    assert is_allowed_warning(logger_name, message) is expected, (
        "The observer warning allowlist must bind each form to its owner."
    )


@pytest.mark.parametrize(
    "prefix",
    [
        "operation=session_read category=cli provider_tag=0123456789abcdef",
        "operation=session_read category=protocol provider_tag=0123456789abcdef",
        "operation=session_binding.owner category=storage error=OperationalError",
        "operation=batch_activity.projection category=storage error=OperationalError",
        (
            "operation=session_read category=storage error=OperationalError "
            "provider_tag=0123456789abcdef"
        ),
        (
            "operation=session_read category=deadline timeout=0.02 "
            "provider_tag=0123456789abcdef"
        ),
    ],
)
def test_owner_warning_contract(prefix: str) -> None:
    """A warning belongs to the read service and carries only pseudonymous tags."""
    owner = "ishiban.session_reads"
    message = f"{prefix} workspace_tag=0123456789abcdef session_tag=fedcba9876543210"
    assert is_allowed_warning(owner, message), "Accept the documented warning."
    assert not is_allowed_warning("ishiban.collector", message), "Check ownership."
    assert not is_allowed_warning(owner, message + " payload"), "Reject extra data."
    assert not is_allowed_warning(owner, message.replace("fedcba9876543210", "raw")), (
        "Reject raw identifiers."
    )
