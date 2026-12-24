"""Check which documents a roadmap draft offers before any edit."""

import typing as typ

import pytest

from ishiban.roadmap_bank import read_bank
from ishiban.roadmap_documents import readable_settings
from ishiban.roadmap_files import BankFiles
from ishiban.roadmap_profile import (
    DocumentChoice,
    DocumentSource,
    document_choice,
    select_profile,
)

if typ.TYPE_CHECKING:
    import pathlib

_PROJECT = DocumentChoice(DocumentSource.PROJECT, DocumentSource.PROJECT)
_TEMPLATE = DocumentChoice(DocumentSource.TEMPLATE, DocumentSource.TEMPLATE)
_UNDECIDED = DocumentChoice(DocumentSource.DISCOVERED, DocumentSource.TEMPLATE)
_SAID_NONE = DocumentChoice(DocumentSource.DISCOVERED, DocumentSource.PROJECT)
_LISTED: dict[str, object] = {"references": ["docs/t.md"]}


@pytest.mark.parametrize(
    ("profile", "defaults", "expected"),
    [
        ({"references": ["docs/a.md"]}, _LISTED, _PROJECT),
        ({"references": ["docs/a.md"]}, None, _PROJECT),
        ({"references": []}, _LISTED, _SAID_NONE),
        ({"references": []}, {}, _SAID_NONE),
        ({"document_source": "template"}, {}, _TEMPLATE),
        ({"document_source": "template"}, None, _TEMPLATE),
        ({}, _LISTED, _TEMPLATE),
        ({}, {"references": []}, _UNDECIDED),
        ({}, {}, _UNDECIDED),
        ({}, None, _UNDECIDED),
    ],
)
def test_one_rule_covers_every_profile_and_template(
    profile: dict[str, object],
    defaults: dict[str, object] | None,
    expected: DocumentChoice,
) -> None:
    """A saved list wins, then a template list, then repository files."""
    assert document_choice(select_profile(profile), defaults) == expected, (
        "Choose documents from the profile and the template alone."
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("---\nfocus: local\n---\nbody", {"focus": "local"}),
        ("body", {}),
        ("---\nskills: [\n---\nbody", None),
        ("---\nno closing line", None),
    ],
)
def test_an_unreadable_header_differs_from_an_empty_one(
    source: str, expected: dict[str, object] | None
) -> None:
    """The caller must decide what a header that cannot be read means."""
    assert readable_settings(source) == expected, "Report an unreadable header."


@pytest.mark.parametrize(
    ("header", "source"),
    [
        ("references: [docs/t.md]", DocumentSource.TEMPLATE),
        ("focus: x", "discovered"),
    ],
)
def test_the_bank_reports_the_template_list(
    tmp_path: pathlib.Path, header: str, source: str
) -> None:
    """A template's own list is inherited until the project saves a choice."""
    files = BankFiles(tmp_path)
    files.write_template("Listed", f"---\n{header}\n---\nbody")
    files.write_profile("a/b", "---\ntemplate: Listed.md\n---\n")
    bank = read_bank(files, "a/b")
    assert bank["documents"] == {"source": source, "fallback": "template"}, (
        "Describe the documents that the draft starts with."
    )
    assert bank["references"] is None, "Save nothing on the project's behalf."
