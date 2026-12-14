"""Translate stored snapshot rows into trusted background-source facts.

The stored snapshot is the only source here: each saved projection row names a
session and its ``backgroundTaskSources``. ``ishiban.background_state``
consumes these validated rows to hydrate the tracker before collector
refreshes, and ``ishiban.collector`` supplies the snapshot.
"""

from ishiban.background_state import BACKGROUND_SOURCES


def _stored_source_row(item: object) -> tuple[str, frozenset[str]] | None:
    """Validate one retained projection's source identity and labels.

    Returns
    -------
    tuple[str, frozenset[str]] or None
        Recognized source facts, or ``None`` for an invalid row.
    """
    if not isinstance(item, dict):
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
