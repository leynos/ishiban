"""Describe one session's visible history independently of its provider.

Adapters build ``SessionHistory`` with their own upstream identity. The owner
route in ``ishiban.session_reads`` checks it with ``is_valid_history`` before
the public identity replaces it, so every provider meets the same bounds.
"""

import typing as typ

import msgspec

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain

MAX_HISTORY_BYTES = 4 * 1024 * 1024
MAX_HISTORY_ENTRIES = 250
MAX_TURN_EVIDENCE_IDS = MAX_HISTORY_ENTRIES
MAX_TURN_EVIDENCE_ID_BYTES = 2 * 1024 * 1024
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
    if history.session_id != external_id or len(external_id) > MAX_HISTORY_BYTES:
        return False
    if len(history.entries) > MAX_HISTORY_ENTRIES:
        return False
    if history.total is not None and len(history.entries) > history.total:
        return False
    return _fits_history_budget(history)


def _fits_history_budget(history: SessionHistory) -> bool:
    """Bound a provider reply before it enters the worker cache.

    Returns
    -------
    bool
        False when escaped text or metadata exceeds the encoded budget.
    """
    # Count the envelope once and each escaped entry separately. A provider
    # cannot force allocation of an oversized encoded conversation.
    empty = msgspec.structs.replace(history, entries=())
    remaining = MAX_HISTORY_BYTES - len(msgspec.json.encode(empty))
    for index, entry in enumerate(history.entries):
        author = entry.author
        identity = (author.name, author.turn_id) if author else ()
        fields = (entry.id, entry.timestamp, *identity)
        if any(isinstance(value, str) and len(value) > remaining for value in fields):
            return False
        if len(entry.text) > MAX_HISTORY_TEXT_BYTES or (
            len(entry.text.encode()) > MAX_HISTORY_TEXT_BYTES
        ):
            return False
        remaining -= len(msgspec.json.encode(entry)) + int(index > 0)
        if remaining < 0:
            return False
    return remaining >= 0


def check_turn_scope(wanted: set[str]) -> TurnEvidence | None:
    """Reject an empty or oversized selection before touching the journal.

    Returns
    -------
    TurnEvidence | None
        For example, 251 distinct IDs leave every turn undecorated.
    """
    if not wanted:
        return TurnEvidence({}, [], "empty_scope")
    if len(wanted) > MAX_TURN_EVIDENCE_IDS or (
        sum(len(turn_id.encode()) for turn_id in wanted) > MAX_TURN_EVIDENCE_ID_BYTES
    ):
        return TurnEvidence({}, sorted(wanted), "oversize")
    return None


def turn_row_budget(wanted: set[str]) -> int:
    """Bound the rows needed to detect conflicting turn identities.

    Returns
    -------
    int
        For example, one requested ID allows two matching rows. A third
        signals that the lookup cannot establish complete coverage.
    """
    return 2 * len(wanted)


def attribute_turns(
    wanted: set[str], candidates: cabc.Iterable[domain.Turn], *, row_count: int
) -> TurnEvidence:
    """Attribute each requested identity to at most one retained turn.

    Pass the row count alongside lazy candidates so that an incomplete
    selection can be discarded before decoding any potentially damaged row.

    Returns
    -------
    TurnEvidence
        For example, two turns sharing an assistant ID leave that ID
        undecorated while their distinct user IDs remain eligible.
    """
    if row_count > turn_row_budget(wanted):
        return TurnEvidence({}, sorted(wanted), "incomplete")
    matches: dict[str, domain.Turn] = {}
    ambiguous: set[str] = set()
    for turn in candidates:
        for turn_id in wanted.intersection((turn.user_turn_id, turn.assistant_turn_id)):
            if turn_id in matches:
                ambiguous.add(turn_id)
            else:
                matches[turn_id] = turn
    for turn_id in ambiguous:
        del matches[turn_id]
    return TurnEvidence(matches, sorted(ambiguous), "ambiguous" if ambiguous else None)
