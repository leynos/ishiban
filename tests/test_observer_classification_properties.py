"""Check that error classification keeps only safe fields of any JSON type."""

import json
import typing as typ

from hypothesis import given
from hypothesis import strategies as st

from ishiban.observer_diagnostics import observer_error_summary

_ALLOWED = (
    "rate_limited",
    "server_error",
    "unavailable",
    "timeout",
    "unauthorized",
    "forbidden",
    "not_found",
    "conflict",
    "bad_request",
    "internal",
)
# Long headlines must give way to the classification, so draw them often.
_HEADLINES = st.one_of(
    st.text(alphabet="abc :", min_size=1, max_size=20),
    st.text(alphabet="abc", min_size=170, max_size=400),
)
# Half are valid, so that both levels often compete with a usable status.
_STATUSES = st.one_of(
    st.integers(100, 599), st.sampled_from([None, -429, 0, 99, 600, 9999])
)
_CODES = st.one_of(st.none(), st.sampled_from(_ALLOWED), st.text(max_size=20))
# Either safe field may be missing. The others must never reach the summary.
_FIELDS = st.fixed_dictionaries(
    {"requestId": st.just("S3CRET"), "url": st.just("S3CRET")},
    optional={"status": _STATUSES, "originalCode": _CODES},
)
_NEITHER_TEXT_NOR_INTEGER = st.one_of(
    st.booleans(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.lists(st.integers(), max_size=2),
)
_MISTYPED = st.one_of(
    st.tuples(st.just("status"), _NEITHER_TEXT_NOR_INTEGER | st.text(max_size=5)),
    st.tuples(st.just("originalCode"), _NEITHER_TEXT_NOR_INTEGER | st.integers()),
)


def _summary(
    headline: str, nested: dict[str, typ.Any], top: dict[str, typ.Any]
) -> str | None:
    """Summarize one Lody error line that carries both levels of context.

    Returns
    -------
    str or None
        The production summary, for example a headline and its status.
    """
    context = json.dumps({**top, "streamsContext": nested})
    line = json.dumps({"type": "error", "error": f"{headline} ({context})"})
    return observer_error_summary(line.encode())


@given(headline=_HEADLINES, nested=_FIELDS, top=_FIELDS)
def test_classification_prefers_the_nested_field_and_leaks_nothing(
    headline: str, nested: dict[str, typ.Any], top: dict[str, typ.Any]
) -> None:
    """Choose each field alone: nested when valid, then top level, then none."""
    statuses = [level.get("status") for level in (nested, top)]
    codes = [level.get("originalCode") for level in (nested, top)]
    status = next((s for s in statuses if s is not None and 100 <= s <= 599), None)
    code = next((c for c in codes if c in _ALLOWED), None)
    parts = [f"HTTP {status}"] if status is not None else []
    parts += [code] if code is not None else []
    suffix = f" ({', '.join(parts)})" if parts else ""
    kept = headline.strip()[: 200 - len(suffix)].rstrip() or "unspecified"
    assert _summary(headline, nested, top) == f"Lody observer error: {kept}{suffix}", (
        "Report only the headline and the chosen classification."
    )


@given(headline=_HEADLINES, mistyped=_MISTYPED, is_nested=st.booleans())
def test_a_mistyped_field_discards_the_whole_context(
    headline: str, mistyped: tuple[str, object], *, is_nested: bool
) -> None:
    """Trust nothing beside a boolean, fraction, list or wrongly typed scalar."""
    valid = {"status": 429, "originalCode": "rate_limited"}
    broken = {**valid, mistyped[0]: mistyped[1]}
    nested, top = (broken, valid) if is_nested else (valid, broken)
    kept = headline.strip()[:200].rstrip() or "unspecified"
    assert _summary(headline, nested, top) == f"Lody observer error: {kept}", (
        "Fall back to the bare headline."
    )
