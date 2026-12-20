"""Translate stored snapshot rows into trusted background-source facts.

The collector hydrates its tracker from validated projection rows. The journal
writer merges the native probe and catalogue contributions under the same
write guard, so neither source can overwrite the other's newer evidence.
"""

import typing as typ

import msgspec

from ishiban.background_state import BACKGROUND_SOURCES
from ishiban.source_policy import owns_collector
from ishiban.storage.projection_evidence import is_present_projection

if typ.TYPE_CHECKING:
    from ishiban.domain import CatalogueEntry


def _stored_source_row(item: object) -> tuple[str, frozenset[str]] | None:
    """Validate one retained projection's source identity and labels.

    Returns
    -------
    tuple[str, frozenset[str]] or None
        Recognized source facts, or ``None`` for an invalid row.
    """
    if not isinstance(item, dict):
        return None
    if item.get("removed") is True:
        return None
    session_id = item.get("sessionId")
    sources = item.get("backgroundTaskSources")
    if not isinstance(session_id, str) or not session_id:
        return None
    if not isinstance(sources, list):
        return None
    return session_id, frozenset(
        source
        for source in sources
        if isinstance(source, str) and source in BACKGROUND_SOURCES
    )


def stored_background_sources(
    snapshot: dict[str, object],
) -> list[tuple[str, frozenset[str]]]:
    """Read recognized source facts without exposing saved JSON to domain policy.

    Returns
    -------
    list[tuple[str, frozenset[str]]]
        Valid session IDs paired with recognized source labels.

    Examples
    --------
    >>> stored_background_sources({"sessions": []})
    []
    """
    sessions = snapshot.get("sessions")
    if not isinstance(sessions, list):
        return []
    return [row for item in sessions if (row := _stored_source_row(item)) is not None]


def retain_peer_native_status(
    provider: str, entry: CatalogueEntry, previous: dict[str, object] | None
) -> CatalogueEntry:
    """Merge the last native probe into a peer's independent metadata refresh.

    Returns
    -------
    CatalogueEntry
        For example, a new schedule joins an existing native badge until a
        negative native probe clears the latter.
    """
    native = "native_background"
    if owns_collector(provider) or native in entry.background_task_sources:
        return entry
    if not is_present_projection(previous):
        return entry
    stored = _stored_source_row(previous)
    if stored is None or native not in stored[1]:
        return entry
    return msgspec.structs.replace(
        entry,
        has_background_task=True,
        background_task_sources=[*entry.background_task_sources, native],
    )


def merge_native_sources(
    provider: str, entry: CatalogueEntry, previous: dict[str, object]
) -> CatalogueEntry | None:
    """Change just the native contribution for an independently published peer.

    Returns
    -------
    CatalogueEntry or None
        For example, a negative probe retains a schedule committed after the
        sweep began. An unreadable source list prevents publication.
    """
    if owns_collector(provider):
        return entry
    stored = previous.get("backgroundTaskSources")
    if not isinstance(stored, list) or not all(
        isinstance(item, str) for item in stored
    ):
        return None
    sources = [source for source in stored if source != "native_background"]
    if "native_background" in entry.background_task_sources:
        sources.append("native_background")
    return msgspec.structs.replace(
        entry, has_background_task=bool(sources), background_task_sources=sources
    )
