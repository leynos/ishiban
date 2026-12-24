"""Convert portable Markdown documents to and from plain settings.

The renderer and the prompt bank share this YAML boundary, so both accept the
same bounded, alias-free subset.
"""

import re
import typing as typ

import yaml

from ishiban.roadmap_profile import problem

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_MAX_YAML = 32768


def options(text: str) -> dict[str, object]:
    """Accept simple YAML settings, for example 'skills: [rust-router]'.

    Returns
    -------
    dict
        Scalars and lists of strings, with nested defaults flattened.
    """
    if len(text.encode()) > _MAX_YAML or any(
        isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(text)
    ):
        problem("Keep YAML under 32 KiB and omit aliases.")
    raw = yaml.safe_load(text)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        problem("Use a YAML mapping for defaults.")
    defaults = raw.pop("defaults", {})
    if not isinstance(defaults, dict):
        problem("Expected a mapping under defaults.")
    merged = {**defaults, **raw}
    _validate_fields(merged)
    return merged


def _validate_fields(merged: dict[str, object]) -> None:
    """Only flat data is available to templates."""
    for key, value in merged.items():
        if not isinstance(key, str) or not key.isidentifier():
            problem("Use variable names as option keys.")
        if isinstance(value, list) and all(isinstance(i, str) for i in value):
            continue
        if not isinstance(value, str | int | float | bool | type(None)):
            problem("Options must be scalars or lists of strings.")


def split_document(source: str) -> tuple[dict[str, object], str]:
    """Separate optional YAML from Markdown, preserving the profile body.

    Returns
    -------
    tuple
        Settings and the remaining Markdown.
    """
    text = source.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    end = re.search(r"(?m)^---[ \t]*(?:\n|$)", text[4:])
    if not end:
        problem("Close the YAML header with --- on its own line.")
    return options(text[4 : 4 + end.start()]), text[4 + end.end() :]


def readable_settings(source: str) -> dict[str, object] | None:
    """Read a document's settings, telling an invalid header from an empty one.

    A template with a broken header must still open for repair in the editor.

    Returns
    -------
    dict or None
        For example, ``{"references": ["docs/design.md"]}``. An absent header
        gives no settings, and one that cannot be read gives None.
    """
    try:
        return split_document(source)[0]
    except ValueError, yaml.YAMLError:
        return None


def format_options(settings: cabc.Mapping[str, object]) -> str:
    """Write settings for the editor, for example ``focus: local``.

    Returns
    -------
    str
        YAML in the given order, or nothing for no settings.
    """
    if not settings:
        return ""
    return yaml.safe_dump(dict(settings), allow_unicode=True, sort_keys=False)


def join_document(settings: cabc.Mapping[str, object], body: str) -> str:
    """Put settings above a Markdown body, refusing a header we could not reread.

    Returns
    -------
    str
        The complete document.
    """
    header = format_options(settings)
    options(header)
    return f"---\n{header}---\n{body}"
