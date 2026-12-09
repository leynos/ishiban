"""Only timestamps naming one unambiguous instant are accepted."""

import datetime as dt

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.timestamps import parse_aware_timestamp


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "2026-12-03T10:00:00.000+00:00",
            dt.datetime(2026, 12, 3, 10, tzinfo=dt.UTC),
        ),
        ("2026-12-03T10:00:00Z", dt.datetime(2026, 12, 3, 10, tzinfo=dt.UTC)),
        (
            "2026-12-03T12:00:00+02:00",
            dt.datetime(2026, 12, 3, 10, tzinfo=dt.UTC),
        ),
        ("2026-12-03T10:00:00", None),
        ("2026-12-03", None),
        ("yesterday", None),
        ("", None),
    ],
)
def test_parse_aware_timestamp(value: str, expected: dt.datetime | None) -> None:
    """Offsets are honoured, and naive or malformed values are unusable."""
    assert parse_aware_timestamp(value) == expected, (
        "Only an explicit offset identifies a comparable instant."
    )


@given(
    moment=st.datetimes(),
    offset_minutes=st.integers(min_value=-23 * 60, max_value=23 * 60),
)
def test_aware_isoformat_round_trips(moment: dt.datetime, offset_minutes: int) -> None:
    """Every fixed-offset instant survives formatting and parsing unchanged."""
    # Named zones can produce ambiguous or imaginary local times; the journal
    # and Lody only ever write fixed offsets.
    zone = dt.timezone(dt.timedelta(minutes=offset_minutes))
    aware = moment.replace(tzinfo=zone)
    assert parse_aware_timestamp(aware.isoformat()) == aware, (
        "A journal timestamp must parse back to the instant it recorded."
    )
