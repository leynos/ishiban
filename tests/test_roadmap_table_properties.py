"""Check that an uneven table is found wherever an export can hold one."""

import typing as typ

from hypothesis import given
from hypothesis import strategies as st

from ishiban import roadmap_exporter

_WORDS = st.text(max_size=4)
_LEAVES = st.none() | st.booleans() | st.integers() | _WORDS


@st.composite
def _tables(draw: st.DrawFn) -> dict[str, list[typ.Any]]:
    """Draw a table whose rows are all as wide as its header.

    Returns
    -------
    dict[str, list[Any]]
        For example, ``{"header": ["A"], "rows": [["1"], ["2"]]}``.
    """
    width = draw(st.integers(0, 4))
    row = st.lists(_WORDS, min_size=width, max_size=width)
    return {"header": draw(row), "rows": draw(st.lists(row, max_size=4))}


_DOCUMENTS = st.recursive(
    _LEAVES | _tables(),
    lambda child: (
        st.lists(child, max_size=3)
        | st.dictionaries(st.sampled_from(["phases", "steps", "entries"]), child)
    ),
    max_leaves=12,
)


@given(document=_DOCUMENTS)
def test_even_tables_are_accepted_at_any_depth(document: object) -> None:
    """No document is refused while every row fits its header."""
    assert not roadmap_exporter._has_uneven_table(document), "Accept even tables."


@given(
    table=_tables(),
    change=st.sampled_from([-1, 1, 2]),
    position=st.integers(0, 4),
    wrappers=st.lists(st.tuples(st.booleans(), _DOCUMENTS, st.booleans()), max_size=6),
)
def test_one_uneven_row_is_found_at_any_depth(
    table: dict[str, list[typ.Any]],
    change: int,
    position: int,
    wrappers: list[tuple[bool, object, bool]],
) -> None:
    """One row of another width refuses the document, whatever surrounds it."""
    width = len(table["header"]) + change
    if width < 0:
        width = 1
    table["rows"].insert(position, ["cell"] * width)
    node: object = table
    for is_mapping, sibling, is_first in wrappers:
        pair = [node, sibling] if is_first else [sibling, node]
        node = dict(zip(("a", "b"), pair, strict=True)) if is_mapping else pair
    assert roadmap_exporter._has_uneven_table(node), "Find the uneven row."
