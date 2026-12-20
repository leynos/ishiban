"""Require an explicit source on each storage command and recorded event."""

import typing as typ

import pytest
from storage_support import envelope

from ishiban.storage.journal_writer import JournalEvent, ValidatedEnvelope

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@pytest.mark.parametrize(
    ("record", "fields"),
    [
        (ValidatedEnvelope, {"envelope": envelope(1)}),
        (
            JournalEvent,
            {
                "source": "collector",
                "event_type": "ready",
                "payload": {},
                "received_at": "now",
            },
        ),
    ],
)
def test_journal_records_require_explicit_owner(
    record: cabc.Callable[..., object], fields: dict[str, object]
) -> None:
    """Missing provider identity must never confer primary write rights."""
    with pytest.raises(TypeError, match="provider_instance"):
        record(**fields)
