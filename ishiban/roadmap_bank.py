"""Read and atomically replace portable local roadmap configuration."""

import hashlib
import json
import pathlib
import re
import tempfile
import threading

import msgspec
import yaml

from ishiban.roadmap_examples import BUILTINS, STATELET
from ishiban.roadmap_render import (
    options,
    problem,
    references,
    split_document,
    validate_template,
)

_LOCK = threading.Lock()
_MAX_FILES = 64
_MAX_FILE = 65536
_MAX_BANK = 1048576
_NAME = re.compile(r"[\w][\w .-]{0,79}")


class SaveTemplate(msgspec.Struct, tag="template", forbid_unknown_fields=True):
    """Save a named user template without modifying other projects."""

    revision: str
    name: str
    source: str


class SaveProfile(msgspec.Struct, tag="project", forbid_unknown_fields=True):
    """Persist one template association and optional document overrides."""

    revision: str
    template: str
    references: list[str] | None
    options: str


class StaleBankError(ValueError):
    """A different tab or editor changed a file after the last read."""


def _read(path: pathlib.Path) -> str:
    """Read a regular UTF-8 document with a hard size limit.

    Returns
    -------
    str
        The UTF-8 Markdown source.
    """
    if path.is_symlink() or not path.is_file():
        problem("Expected a regular Markdown file.")
    with path.open("rb") as stream:
        data = stream.read(_MAX_FILE + 1)
    if len(data) > _MAX_FILE:
        problem("A configuration file exceeds 64 KiB.")
    return data.decode()


def _directory(parent: pathlib.Path, name: str) -> pathlib.Path:
    """Keep the configuration tree inside the operator-selected root.

    Returns
    -------
    pathlib.Path
        A child of the chosen root.
    """
    path = parent / name
    if path.is_symlink():
        problem("Configuration folders cannot be symbolic links.")
    return path


def _validate_bank(templates: dict[str, str]) -> None:
    """Bound the entire response as well as individual documents."""
    if (
        len(templates) > _MAX_FILES
        or sum(len(s.encode()) for s in templates.values()) > _MAX_BANK
    ):
        problem("Keep at most 64 templates totalling up to 1 MiB.")


def _templates(root: pathlib.Path) -> dict[str, str]:
    """Merge user documents with the immutable starter set.

    Returns
    -------
    dict
        Names mapped to editable template sources.
    """
    result = BUILTINS.copy()
    for path in _directory(root, "templates").glob("*.md"):
        if path.stem in BUILTINS or not _NAME.fullmatch(path.stem):
            problem("Use a distinct template name of up to 80 characters.")
        result[path.stem] = _read(path)
        _validate_bank(result)
    return result


def _write(path: pathlib.Path, source: str) -> None:
    """Replace a single file after writing its complete content privately."""
    if len(source.encode()) > _MAX_FILE:
        problem("The document exceeds 64 KiB.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as stream:
        stream.write(source.encode())
        stream.close()
        pathlib.Path(stream.name).replace(path)


def _profile(update: SaveProfile, previous: str, templates: dict[str, str]) -> str:
    """Keep the profile's Markdown notes while replacing its settings.

    Returns
    -------
    str
        The new project file including any existing notes.
    """
    if update.template not in templates:
        problem("Choose an existing template.")
    values = options(update.options)
    if {"template", "references"} & values.keys():
        problem("Use the template and document controls for those fields.")
    values["template"] = update.template + ".md"
    if update.references is not None:
        values["references"] = references(update.references)
    _, body = split_document(previous)
    header = yaml.safe_dump(values, allow_unicode=True, sort_keys=False)
    options(header)
    return f"---\n{header}---\n{body}"


def bank(
    root: pathlib.Path, repo: str, update: SaveProfile | SaveTemplate | None = None
) -> dict[str, object]:
    """Serialize revision checks inside the worker thread, even on cancellation.

    Returns
    -------
    dict
        The current profile and templates after a read or save.
    """
    with _LOCK:
        return _apply(root, repo, update)


def _apply(
    root: pathlib.Path, repo: str, update: SaveProfile | SaveTemplate | None = None
) -> dict[str, object]:
    """Load or update a validated owner/repository, for example leynos/statelet.

    Returns
    -------
    dict
        The current bank and project profile with a revision for conditional writes.

    Raises
    ------
    StaleBankError
        If another editor changed the profile or bank before saving.
    """
    templates = _templates(root)
    owner, _, name = repo.partition("/")
    profile = _directory(_directory(root, "projects"), owner) / f"{name}.proj.md"
    source = STATELET if repo == "leynos/statelet" else ""
    if profile.exists() or profile.is_symlink():
        source = _read(profile)
    raw = json.dumps([repo, templates, source], sort_keys=True).encode()
    revision = hashlib.sha256(raw).hexdigest()
    if update is None:
        return _projection(templates, source, revision)
    if revision != update.revision:
        raise StaleBankError
    if isinstance(update, SaveProfile):
        _write(profile, _profile(update, source, templates))
    else:
        _save_template(root, templates, update)
    return _apply(root, repo)


def _save_template(
    root: pathlib.Path, templates: dict[str, str], update: SaveTemplate
) -> None:
    """Validate and persist one named template within the bounded bank."""
    if update.name in BUILTINS or not _NAME.fullmatch(update.name):
        problem("Choose a distinct template name without path separators.")
    validate_template(update.source)
    _validate_bank({**templates, update.name: update.source})
    _write(_directory(root, "templates") / f"{update.name}.md", update.source)


def _projection(
    templates: dict[str, str], source: str, revision: str
) -> dict[str, object]:
    """Resolve a vault-style template link by basename inside the local bank.

    Returns
    -------
    dict
        Settings suitable for the editor.
    """
    values, _ = split_document(source)
    link = str(values.pop("template", "Implement")).strip("[]").partition("|")[0]
    selected = pathlib.PurePosixPath(link).name.removesuffix(".md")
    docs = references(values.pop("references")) if "references" in values else None
    return {
        "templates": templates,
        "template": selected,
        "revision": revision,
        "builtins": list(BUILTINS),
        "references": docs,
        "options": yaml.safe_dump(values, allow_unicode=True, sort_keys=False)
        if values
        else "",
    }
