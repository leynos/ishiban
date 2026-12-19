"""Property tests for exact dashboard timestamp, activity, and family ordering."""

import datetime as dt
import fractions
import string

import hypothesis
from hypothesis import strategies as st

from ishiban.dashboard_families import (
    _compare_activity_members,
    _compare_timestamps,
    _parse_timestamp,
    group_families,
    select_activity_member,
)

_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _format_offset(
    offset_hours: int, offset_minutes: int, *, use_zulu: bool
) -> tuple[int, str]:
    """Compute signed offset seconds and formatted ISO offset suffix.

    Returns
    -------
    tuple[int, str]
        Signed offset in seconds and either ``"Z"`` or ``"+/-HH:MM"``.
    """
    sign = "-" if offset_hours < 0 else "+"
    abs_hours = abs(offset_hours)
    offset_seconds = (abs_hours * 3_600 + offset_minutes * 60) * (
        -1 if offset_hours < 0 else 1
    )
    suffix = (
        "Z"
        if use_zulu and offset_seconds == 0
        else f"{sign}{abs_hours:02d}:{offset_minutes:02d}"
    )
    return offset_seconds, suffix


@st.composite
def _iso_timestamp(draw: st.DrawFn) -> tuple[str, fractions.Fraction]:
    """Generate an aware ISO timestamp and its exact UTC instant as a Fraction.

    Returns
    -------
    tuple[str, fractions.Fraction]
        Formatted ISO timestamp string and exact UTC seconds since epoch.
    """
    utc_seconds = draw(st.integers(min_value=0, max_value=2_000_000_000))
    fraction = draw(st.text(alphabet=string.digits, min_size=0, max_size=12))
    offset_seconds, offset_part = _format_offset(
        draw(st.integers(min_value=-23, max_value=23)),
        draw(st.integers(min_value=0, max_value=59)),
        use_zulu=draw(st.booleans()),
    )
    local_dt = _EPOCH + dt.timedelta(seconds=utc_seconds + offset_seconds)
    fraction_part = f".{fraction}" if fraction else ""
    text = f"{local_dt.strftime('%Y-%m-%dT%H:%M:%S')}{fraction_part}{offset_part}"
    exact = fractions.Fraction(utc_seconds) + (
        fractions.Fraction(int(fraction), 10 ** len(fraction))
        if fraction
        else fractions.Fraction(0)
    )
    return text, exact


@st.composite
def _family_member(draw: st.DrawFn, session_id: str) -> dict[str, object]:
    """Generate one minimal session projection for activity-member selection.

    Returns
    -------
    dict[str, object]
        Session projection carrying state, recency, creation time, and ID.
    """
    created_text, _ = draw(_iso_timestamp())
    recency_checked = draw(st.booleans())
    history_choice = draw(st.sampled_from(["absent", "null", "timestamp"]))
    member: dict[str, object] = {
        "sessionId": session_id,
        "state": draw(st.sampled_from(["running", "idle", "waiting", "pending"])),
        "createdAt": created_text,
        "recencyChecked": recency_checked,
    }
    match history_choice:
        case "null":
            member["latestHistoryAt"] = None
        case "timestamp":
            history_text, _ = draw(_iso_timestamp())
            member["latestHistoryAt"] = history_text
        case _:
            pass
    return member


@hypothesis.settings(max_examples=50, deadline=None)
@hypothesis.given(
    left=_iso_timestamp(),
    middle=_iso_timestamp(),
    right=_iso_timestamp(),
)
def test_compare_timestamps_matches_exact_utc_order(
    left: tuple[str, fractions.Fraction],
    middle: tuple[str, fractions.Fraction],
    right: tuple[str, fractions.Fraction],
) -> None:
    """Timestamp comparison is antisymmetric, transitive, and exact across offsets."""
    parsed_left = _parse_timestamp(left[0])
    parsed_middle = _parse_timestamp(middle[0])
    parsed_right = _parse_timestamp(right[0])
    assert parsed_left is not None, "Generated ISO timestamp must parse."
    assert parsed_middle is not None, "Generated ISO timestamp must parse."
    assert parsed_right is not None, "Generated ISO timestamp must parse."

    expected_lm = (right_val := middle[1]) > left[1]
    expected_sign = int(expected_lm) - int(right_val < left[1])
    actual_lm = _compare_timestamps(parsed_left, parsed_middle)
    assert actual_lm == expected_sign, (
        "Newest-first comparison must match exact UTC Fraction ordering."
    )
    assert _compare_timestamps(parsed_middle, parsed_left) == -actual_lm, (
        "Timestamp comparison must be antisymmetric."
    )
    if actual_lm <= 0 and _compare_timestamps(parsed_middle, parsed_right) <= 0:
        assert _compare_timestamps(parsed_left, parsed_right) <= 0, (
            "Timestamp comparison must be transitive."
        )


@hypothesis.settings(max_examples=40, deadline=None)
@hypothesis.given(
    utc_seconds=st.integers(min_value=0, max_value=2_000_000_000),
    offset_hours=st.integers(min_value=-12, max_value=12),
    trailing_zeros=st.integers(min_value=0, max_value=6),
)
def test_equal_instants_with_different_offsets_compare_equal(
    utc_seconds: int,
    offset_hours: int,
    trailing_zeros: int,
) -> None:
    """Identical UTC instants with distinct offsets and trailing zeros tie."""
    utc_text = (
        (_EPOCH + dt.timedelta(seconds=utc_seconds)).strftime("%Y-%m-%dT%H:%M:%S")
        + ".25"
        + ("0" * trailing_zeros)
        + "Z"
    )
    local_dt = _EPOCH + dt.timedelta(seconds=utc_seconds + offset_hours * 3_600)
    sign = "-" if offset_hours < 0 else "+"
    offset_text = (
        f"{local_dt.strftime('%Y-%m-%dT%H:%M:%S')}.25{sign}{abs(offset_hours):02d}:00"
    )
    assert (
        _compare_timestamps(_parse_timestamp(utc_text), _parse_timestamp(offset_text))
        == 0
    ), "Equal instants across offsets and trailing zeros must compare equal."


@hypothesis.settings(max_examples=50, deadline=None)
@hypothesis.given(data=st.data())
def test_select_activity_member_is_order_independent(data: st.DataObject) -> None:
    """Selected activity member is invariant under reordering and never beaten."""
    is_recency_incomplete = data.draw(st.booleans())
    count = data.draw(st.integers(min_value=1, max_value=6))
    members = [data.draw(_family_member(f"s-{idx}")) for idx in range(count)]
    shuffled = data.draw(st.permutations(members))

    winner = select_activity_member(members, recency_incomplete=is_recency_incomplete)
    assert (
        select_activity_member(
            list(reversed(members)), recency_incomplete=is_recency_incomplete
        )
        == winner
    ), "Reversing input order must not change the selected member."
    assert (
        select_activity_member(shuffled, recency_incomplete=is_recency_incomplete)
        == winner
    ), "Permuting input order must not change the selected member."
    assert all(
        _compare_activity_members(
            winner, other, recency_incomplete=is_recency_incomplete
        )
        <= 0
        for other in members
    ), "Selected member must not lose to any other member in the family."


def _resolve_expected_root(session_id: str, parents: dict[str, str | None]) -> str:
    """Walk the acyclic parent mapping to its canonical root ID.

    Returns
    -------
    str
        Root session ID for ``session_id``.
    """
    current = session_id
    while (parent := parents[current]) is not None:
        current = parent
    return current


@hypothesis.settings(max_examples=50, deadline=None)
@hypothesis.given(
    parent_choices=st.lists(
        st.integers(min_value=-1, max_value=7), min_size=1, max_size=8
    )
)
def test_group_families_partitions_acyclic_forest_by_root(
    parent_choices: list[int],
) -> None:
    """Every session belongs to exactly one group keyed by its resolved root."""
    parents: dict[str, str | None] = {
        f"n-{idx}": (f"n-{choice}" if 0 <= choice < idx else None)
        for idx, choice in enumerate(parent_choices)
    }
    sessions: list[dict[str, object]] = [
        {"sessionId": sid, "parentSessionId": parent_id}
        for sid, parent_id in parents.items()
    ]

    groups = group_families(sessions)
    seen: list[str] = []
    for root_id, root_row, members in groups:
        assert root_row["sessionId"] == root_id, (
            "Each group's root projection must match its root ID."
        )
        member_ids = [str(member["sessionId"]) for member in members]
        seen.extend(member_ids)
        assert all(
            _resolve_expected_root(sid, parents) == root_id for sid in member_ids
        ), "Each group must be keyed by the resolved root of every member."
    assert sorted(seen) == sorted(parents), (
        "Every session must appear in exactly one family group."
    )
