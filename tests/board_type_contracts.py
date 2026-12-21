"""Compile-only checks that diagnostic labels cannot grow with request data."""

import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.board_api import report_owner_failure
    from ishiban.diagnostics import record_read_outcome

    report_owner_failure("workspace", 1, surface="events")
    record_read_outcome("session_binding.owners.events")

    # These are permanent negative tests. If either parameter widens to str,
    # ty fails the gate because the corresponding ignore becomes unused.
    report_owner_failure(
        "workspace",
        1,
        # Reject a surface outside the four board response paths.
        surface="unknown",  # ty: ignore[invalid-argument-type]
    )
    record_read_outcome(
        # Reject a label absent from the bounded counter catalogue.
        "session_binding.owners.unknown"  # ty: ignore[invalid-argument-type]
    )
