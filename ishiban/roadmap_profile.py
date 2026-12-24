"""Decide which template, settings and documents a roadmap prompt uses.

These rules take parsed values and return plain data. ``roadmap_documents``
parses YAML, ``roadmap_files`` owns the disk and ``roadmap_render`` runs the
templates.
"""

import dataclasses as dc
import enum
import hashlib
import json
import pathlib
import re
import typing as typ

import msgspec

if typ.TYPE_CHECKING:
    import collections.abc as cabc

DEFAULT_TEMPLATE = "Implement"
_MAX_TEMPLATES = 64
_MAX_BANK = 1048576
_NAME = re.compile(r"[\w][\w .-]{0,79}")
_CONTROLLED = frozenset({"template", "references", "document_source"})
_OPTIONAL_SETTINGS = (
    "skills",
    "gates",
    "project_focus",
    "test_profile",
    "project_type",
    "research_skill",
    "lody_owner",
    "formal_verification",
)


class DocumentSource(enum.StrEnum):
    """Say which documents an unedited draft uses, for example the project's."""

    PROJECT = "project"
    TEMPLATE = "template"
    DISCOVERED = "discovered"


class DocumentChoice(typ.NamedTuple):
    """The documents to offer, and those to use when discovery finds none.

    The editor applies ``fallback`` because only it knows what discovery found
    for the roadmap on screen. Both rules stay here.
    """

    source: DocumentSource
    fallback: DocumentSource


@dc.dataclass(frozen=True, slots=True)
class ProfileSelection:
    """The template and document choices recorded in one project profile.

    ``references`` is None when the profile lists no documents. In that case
    ``is_inheriting`` tells a saved choice from a profile that never chose.
    """

    template: str
    references: list[str] | None
    settings: dict[str, object]
    is_inheriting: bool = False


def problem(message: str) -> typ.Never:
    """Reject an unsupported option, for example an alias.

    Raises
    ------
    ValueError
        With an operator-facing explanation.
    """
    raise ValueError(message)


def references(value: object) -> list[str]:
    """Deduplicate document references while preserving their order.

    Returns
    -------
    list
        Non-empty paths, for example 'docs/design.md'.
    """
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        problem("Expected references to be a list of document names.")
    items = msgspec.convert(value, type=list[str])
    return list(dict.fromkeys(v.strip() for v in items if v.strip()))


def is_custom_name(name: str, builtins: cabc.Container[str]) -> bool:
    """Tell a usable template name from a path or a built-in, for example ``Brief``.

    Returns
    -------
    bool
        Whether the operator may store a template under this name.
    """
    return name not in builtins and _NAME.fullmatch(name) is not None


def check_bank(templates: cabc.Mapping[str, str]) -> None:
    """Bound the entire response as well as individual documents."""
    if (
        len(templates) > _MAX_TEMPLATES
        or sum(len(s.encode()) for s in templates.values()) > _MAX_BANK
    ):
        problem("Keep at most 64 templates totalling up to 1 MiB.")


def bank_revision(
    repository: str, templates: cabc.Mapping[str, str], profile: str
) -> str:
    """Digest everything the editor shows, so any outside edit is a conflict.

    ADR 0019 records this encoding as the revision contract.

    Returns
    -------
    str
        SHA-256 of the sorted JSON array ``[repository, templates, profile]``.
    """
    raw = json.dumps([repository, dict(templates), profile], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def template_name(link: object) -> str:
    """Resolve a vault-style template link to its name in the local bank.

    Returns
    -------
    str
        For example, ``[[Prompts/Brief.md|Short]]`` selects ``Brief``.
    """
    target = str(link).strip("[]").partition("|")[0]
    return pathlib.PurePosixPath(target).name.removesuffix(".md")


def select_profile(values: cabc.Mapping[str, object]) -> ProfileSelection:
    """Read the choices in a profile, keeping inheritance explicit.

    Returns
    -------
    ProfileSelection
        The choices, plus every setting that has no dedicated control.
    """
    docs = references(values["references"]) if "references" in values else None
    settings = {key: item for key, item in values.items() if key not in _CONTROLLED}
    selected = template_name(values.get("template", DEFAULT_TEMPLATE))
    is_inheriting = docs is None and values.get("document_source") == "template"
    return ProfileSelection(selected, docs, settings, is_inheriting)


def document_choice(
    selection: ProfileSelection, defaults: cabc.Mapping[str, object] | None
) -> DocumentChoice:
    """Decide which documents the editor offers before any edit.

    ``defaults`` is None when the template's header cannot be read. Such a
    template lists nothing that a draft could inherit.

    Returns
    -------
    DocumentChoice
        A saved list wins, then an inherited template list. Otherwise the
        editor offers repository files. A saved empty list never falls back to
        the template's documents.
    """
    if selection.references:
        return DocumentChoice(DocumentSource.PROJECT, DocumentSource.PROJECT)
    if selection.references is not None:
        return DocumentChoice(DocumentSource.DISCOVERED, DocumentSource.PROJECT)
    is_listed = defaults is not None and bool(defaults.get("references"))
    if selection.is_inheriting or is_listed:
        return DocumentChoice(DocumentSource.TEMPLATE, DocumentSource.TEMPLATE)
    return DocumentChoice(DocumentSource.DISCOVERED, DocumentSource.TEMPLATE)


def profile_settings(
    settings: cabc.Mapping[str, object], template: str, docs: list[str] | None
) -> dict[str, object]:
    """Combine edited settings with the template and document choices to save.

    Returns
    -------
    dict
        Profile values. Without a document list, the profile records that it
        inherits the template's documents.
    """
    if _CONTROLLED & settings.keys():
        problem("Use the template and document controls for those fields.")
    values = {**settings, "template": f"{template}.md"}
    if docs is None:
        values["document_source"] = "template"
    else:
        values["references"] = references(docs)
    return values


def effective_settings(
    defaults: cabc.Mapping[str, object],
    overrides: cabc.Mapping[str, object],
    docs: list[str] | None,
) -> dict[str, object]:
    """Apply project settings over template defaults, then choose documents.

    Returns
    -------
    dict
        Every optional setting, blank when nobody set it. An explicit document
        list wins, even when it is empty.
    """
    merged = {**dict.fromkeys(_OPTIONAL_SETTINGS, ""), **defaults, **overrides}
    merged["references"] = references(
        merged.get("references", []) if docs is None else docs
    )
    return merged
