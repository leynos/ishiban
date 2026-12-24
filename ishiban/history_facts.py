"""Describe one session's visible history independently of its provider.

Adapters build ``SessionHistory`` with their own upstream identity. The owner
route in ``ishiban.session_reads`` checks it with ``is_valid_history`` before
the public identity replaces it, so every provider meets the same bounds.
"""

import typing as typ

import msgspec

if typ.TYPE_CHECKING:
    from ishiban import domain

MAX_HISTORY_ENTRIES = 250
MAX_HISTORY_TEXT_BYTES = 256 * 1024


class HistoryAuthor(msgspec.Struct, frozen=True, rename="camel"):
    """Expose only the speaker and turn, omitting account and machine IDs."""

    name: str | None = None
    turn_id: str | None = None


class HistoryMessage(msgspec.Struct, frozen=True):
    """Hold one visible message, for example an assistant reply."""

    index: int
    id: str
    role: typ.Literal["user", "assistant", "system"]
    text: str
    timestamp: str | int | float | None = None
    author: HistoryAuthor | None = None


class SessionHistory(msgspec.Struct, frozen=True):
    """Bind the newest visible messages to one session identity.

    ``total`` is ``None`` when the provider cannot count the conversation, for
    example because it runs on another machine. ``has_more`` still reports
    whether older messages were left out.
    """

    session_id: str
    total: int | None
    entries: tuple[HistoryMessage, ...]
    has_more: bool = False


type EvidenceLimit = typ.Literal["empty_scope", "oversize", "incomplete", "ambiguous"]


class TurnEvidence(typ.NamedTuple):
    """Join retained turn facts to a conversation by exact turn ID.

    ``undecorated`` lists the IDs that must show no facts, for example one that
    two turns supply. ``limit`` says why a lookup could not cover every ID.
    """

    facts: dict[str, domain.Turn]
    undecorated: list[str]
    limit: EvidenceLimit | None = None


def is_valid_history(history: SessionHistory, external_id: str) -> bool:
    """Check one response's identity, counts and text size.

    Returns
    -------
    bool
        For example, a reply for another upstream session is never valid.
    """
    if history.session_id != external_id:
        return False
    if len(history.entries) > MAX_HISTORY_ENTRIES:
        return False
    if history.total is not None and len(history.entries) > history.total:
        return False
    return all(
        len(entry.text.encode()) <= MAX_HISTORY_TEXT_BYTES for entry in history.entries
    )
