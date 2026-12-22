"""Verify template selection, inherited settings and document precedence."""

import typing as typ

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.roadmap_profile import (
    ProfileSelection,
    effective_settings,
    inherits_documents,
    profile_settings,
    select_profile,
    template_name,
)


@pytest.mark.parametrize(
    ("link", "name"),
    [
        ("Implement", "Implement"),
        ("Brief.md", "Brief"),
        ("Roadmap Prompts/Statelet/Brief.md", "Brief"),
        ("[[Prompts/Brief.md|Short]]", "Brief"),
        ("../../outside/Brief.md", "Brief"),
    ],
)
def test_template_links_resolve_inside_the_bank(link: str, name: str) -> None:
    """A vault path contributes only its basename."""
    assert template_name(link) == name, "Never keep a directory from the link."


@pytest.mark.parametrize(
    ("values", "curated", "references", "inherits"),
    [
        ({}, [], None, False),
        ({}, ["a.md"], None, True),
        ({"document_source": "template"}, [], None, True),
        ({"references": ["b.md"]}, ["a.md"], ["b.md"], False),
        ({"references": []}, ["a.md"], [], False),
    ],
)
def test_document_choice(
    values: dict[str, object],
    curated: list[str],
    references: list[str] | None,
    *,
    inherits: bool,
) -> None:
    """A profile's own list wins, and an empty list still counts as a choice."""
    selection = select_profile(values)
    assert selection.references == references, "Keep the profile's own list."
    assert inherits_documents(selection, {"references": curated}) is inherits, (
        "Keep an explicit choice distinct from inheritance."
    )


_NAMES = st.lists(st.sampled_from(["a.md", "b.md", " a.md ", "", "c.md"]), max_size=6)
_SETTINGS = st.dictionaries(
    st.sampled_from(["skills", "focus", "gates"]), st.text(max_size=8), max_size=3
)


@given(settings=_SETTINGS, docs=st.none() | _NAMES)
def test_saved_choices_read_back(
    settings: dict[str, object], docs: list[str] | None
) -> None:
    """Saving and reopening a profile preserves its choices and settings."""
    expected = None
    if docs is not None:
        expected = list(dict.fromkeys(d.strip() for d in docs if d.strip()))
    saved = profile_settings(settings, "Brief", docs)
    assert select_profile(saved) == ProfileSelection(
        "Brief", expected, settings, is_inheriting=docs is None
    ), "A profile must survive a round trip."


@given(defaults=_SETTINGS, overrides=_SETTINGS, docs=st.none() | _NAMES)
def test_project_settings_override_defaults(
    defaults: dict[str, object], overrides: dict[str, object], docs: list[str] | None
) -> None:
    """Each project setting wins, and each other default survives."""
    merged = effective_settings({**defaults, "references": ["d.md"]}, overrides, docs)
    for key in ("skills", "focus", "gates"):
        blank = None if key == "focus" else ""
        expected = overrides.get(key, defaults.get(key, blank))
        assert merged.get(key) == expected, "Apply project settings last."
    if docs is None:
        assert merged["references"] == ["d.md"], "Inherit the curated list."
    else:
        assert "d.md" not in typ.cast("list[str]", merged["references"]), (
            "An explicit list replaces the curated one."
        )


@pytest.mark.parametrize("field", ["template", "references", "document_source"])
def test_controlled_fields_stay_out_of_free_settings(field: str) -> None:
    """The free-form settings cannot contradict a dedicated control."""
    with pytest.raises(ValueError, match="template and document controls"):
        profile_settings({field: "x"}, "Brief", None)
