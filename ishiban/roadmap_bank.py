"""Read and conditionally update the prompt bank through a storage port.

``roadmap_files.BankFiles`` is the production store. ``read_bank`` never
writes, and ``save_bank`` returns the state it wrote without reading it back.
"""

import typing as typ

import msgspec

from ishiban.roadmap_documents import format_options, join_document, split_document
from ishiban.roadmap_documents import options as parse_options
from ishiban.roadmap_examples import BUILTINS, PROFILES
from ishiban.roadmap_profile import (
    bank_revision,
    check_bank,
    inherits_documents,
    is_custom_name,
    problem,
    profile_settings,
    select_profile,
)
from ishiban.roadmap_render import validate_template

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib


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


class BankStore(typ.Protocol):
    """Hold documents by name. Implementations own paths, limits and atomicity."""

    def exclusive(self) -> contextlib.AbstractContextManager[object]:
        """Serialize a read or a checked write with other callers of this store."""
        ...

    def templates(self) -> cabc.Iterable[tuple[str, str]]:
        """Supply each stored template's name and source."""
        ...

    def profile(self, repository: str) -> str | None:
        """Return one repository's profile, or None before the first save."""
        ...

    def write_template(self, name: str, source: str) -> None:
        """Replace one template completely or not at all."""
        ...

    def write_profile(self, repository: str, source: str) -> None:
        """Replace one profile completely or not at all."""
        ...


class _State(typ.NamedTuple):
    """The bank as one repository sees it."""

    repository: str
    templates: dict[str, str]
    profile: str

    @property
    def revision(self) -> str:
        """Identify this exact content, for example before a save.

        Returns
        -------
        str
            Precondition for the next conditional write.
        """
        return bank_revision(self.repository, self.templates, self.profile)


def read_bank(store: BankStore, repository: str) -> dict[str, object]:
    """Describe the bank for owner/repository, for example leynos/statelet.

    Returns
    -------
    dict
        Templates and project profile with a revision for conditional writes.
    """
    with store.exclusive():
        return _projection(_load(store, repository))


def save_bank(
    store: BankStore, repository: str, update: SaveProfile | SaveTemplate
) -> dict[str, object]:
    """Write one document if nothing changed since ``update.revision`` was read.

    The check and the write share the caller's worker thread, so cancelling the
    request cannot separate them. The store's lock covers this process only, so
    an edit that another program makes after the check is replaced.

    Returns
    -------
    dict
        The bank as saved, with its new revision.

    Raises
    ------
    StaleBankError
        If the profile or bank changed before this save read it.
    """
    with store.exclusive():
        state = _load(store, repository)
        if state.revision != update.revision:
            raise StaleBankError
        if isinstance(update, SaveProfile):
            saved = state._replace(profile=_profile(update, state))
            projection = _projection(saved)
            store.write_profile(repository, saved.profile)
        else:
            saved = state._replace(templates=_with_template(update, state.templates))
            projection = _projection(saved)
            store.write_template(update.name, update.source)
        return projection


def _load(store: BankStore, repository: str) -> _State:
    """Merge stored documents with the immutable starter set.

    Returns
    -------
    _State
        Content that the revision covers.
    """
    profile = store.profile(repository)
    if profile is None:
        profile = PROFILES.get(repository, "")
    return _State(repository, _templates(store), profile)


def _templates(store: BankStore) -> dict[str, str]:
    """Read stored templates over the starter set, stopping at the bank limit.

    Returns
    -------
    dict
        Sources by template name.
    """
    templates = BUILTINS.copy()
    for name, source in store.templates():
        if not is_custom_name(name, BUILTINS):
            problem("Use a distinct template name of up to 80 characters.")
        templates[name] = source
        check_bank(templates)
    return templates


def _profile(update: SaveProfile, state: _State) -> str:
    """Keep the profile's Markdown notes while replacing its settings.

    Returns
    -------
    str
        The new project file including any existing notes.
    """
    if update.template not in state.templates:
        problem("Choose an existing template.")
    settings = profile_settings(
        parse_options(update.options), update.template, update.references
    )
    _, body = split_document(state.profile)
    return join_document(settings, body)


def _with_template(update: SaveTemplate, templates: dict[str, str]) -> dict[str, str]:
    """Validate one named template within the bounded bank.

    Returns
    -------
    dict
        Every template after the save.
    """
    if not is_custom_name(update.name, BUILTINS):
        problem("Choose a distinct template name without path separators.")
    validate_template(update.source)
    saved = {**templates, update.name: update.source}
    check_bank(saved)
    return saved


def _template_settings(templates: dict[str, str], name: str) -> dict[str, object]:
    """Read a template's defaults, for example its reference documents.

    A broken imported header must still open for repair in the editor.

    Returns
    -------
    dict
        Settings, or none for a missing template or an invalid header.
    """
    try:
        settings, _ = split_document(templates.get(name, ""))
    except ValueError:
        return {}
    return settings


def _projection(state: _State) -> dict[str, object]:
    """Describe the bank and one profile for the editor.

    Returns
    -------
    dict
        Settings suitable for the editor.
    """
    values, _ = split_document(state.profile)
    selection = select_profile(values)
    return {
        "inheritDocuments": inherits_documents(
            selection, _template_settings(state.templates, selection.template)
        ),
        "templates": state.templates,
        "template": selection.template,
        "revision": state.revision,
        "builtins": list(BUILTINS),
        "references": selection.references,
        "options": format_options(selection.settings),
    }
