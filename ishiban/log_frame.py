"""Render public log entries for both adapters."""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.event_log import LogEntry, LogPage


def _entry(entry: LogEntry) -> dict[str, object]:
    """Name one entry's fields for the browser.

    Returns
    -------
    dict
        The domain fields, with the session ID as ``sessionId``.
    """
    fields = dc.asdict(entry)
    fields["sessionId"] = fields.pop("session_id")
    return fields


def log_frame(page: LogPage) -> dict[str, object]:
    """Render one page as the browser's frame.

    Returns
    -------
    dict
        For example, ``next`` is the cursor to pass back as ``before``. Only a
        first page carries ``repositories`` and ``configs``.
    """
    frame: dict[str, object] = {
        "workspaceId": page.workspace_id,
        "indexedThrough": page.indexed_through,
        "isIndexing": page.is_indexing,
        "entries": [_entry(entry) for entry in page.entries],
        "next": page.next_before,
    }
    if page.repositories is not None:
        frame["repositories"] = list(page.repositories)
    if page.configs is not None:
        frame["configs"] = list(page.configs)
    return frame
