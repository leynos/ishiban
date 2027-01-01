"""Interpret local observations without claiming unobserved Lody commands.

This is the domain of the event log, free of SQL, HTTP and wire formats. It
holds the contracts that its adapters share. ``storage.event_log`` folds
journal rows through ``Observation``, words them with ``log_wording`` and
implements ``LogIndexer`` for ``collector_log``. ``storage.event_log_reader``
implements ``EventLog``, whose pages ``event_log_api`` renders as the JSON that
the ``/log`` page reads.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@dc.dataclass(frozen=True, slots=True)
class LogQuery:
    """Request older observations, for example before local entry 42."""

    before: int | None = None
    repository: str = ""
    config: str = ""
    search: str = ""


class LogUnavailableError(Exception):
    """The collector has yet to publish a readable index."""


class LogIndexError(Exception):
    """A batch failed and left the checkpoint where it was."""

    def __init__(self, after: int | None, journal_id: int | None = None) -> None:
        """Locate the failure, for example an unreadable row 42 after 40.

        ``after`` is the last journal ID known to be indexed. ``journal_id``
        names the row that could not be read, when one row is to blame.
        """
        super().__init__(after, journal_id)
        self.after = after
        self.journal_id = journal_id


type LogKind = typ.Literal["create", "archive", "send", "steer", "turn-end", "error"]

# What a journal row reports: session state, a catalogue refresh or a turn edge.
type Occurrence = typ.Literal["state", "catalogue", "turn-started", "turn-finished"]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class LogEntry:
    """One observed fact about one session, for example a failed turn.

    ``id`` orders entries by journal row and then by position within the row.
    """

    id: int
    session_id: str
    recorded: str
    kind: LogKind
    title: str
    detail: str
    repository: str
    config: str


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class LogPage:
    """Bounded entries, newest first, from one workspace's index.

    ``indexed_through`` is the last journal ID in the index. ``is_indexing``
    warns that recent events are still missing. ``next_before``
    continues below the oldest entry, or is ``None`` at the end. Only a first
    page offers ``repositories`` and ``configs`` to filter by.
    """

    workspace_id: str
    indexed_through: int
    is_indexing: bool
    entries: tuple[LogEntry, ...]
    next_before: int | None
    repositories: tuple[str, ...] | None = None
    configs: tuple[str, ...] | None = None


class LogIndexer(typ.Protocol):
    """Advance the local mirror independently of the read port."""

    @property
    def indexed_through(self) -> int | None:
        """Last journal ID known to be indexed, for example 512."""
        ...

    async def collect_batch(self) -> bool:
        """Return whether another batch awaits immediate processing."""
        ...


class EventLog(typ.Protocol):
    """Read one workspace's mirror independently of board subscriptions."""

    async def page(self, query: LogQuery) -> LogPage:
        """Return a page from the latest committed index checkpoint."""
        ...


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class LatestTurn:
    """The newest turn a session reports, for example a running ``turn-1``."""

    user_turn_id: str = ""
    is_running: bool = False
    has_failed: bool = False
    outcome: str = ""
    error: str = ""


@dc.dataclass(frozen=True, slots=True)
class Evidence:
    """Remember only the state needed to recognize observation edges."""

    archived: bool = False
    message: str = ""
    running: str = ""


@dc.dataclass(frozen=True, slots=True)
class Change:
    """One recognized transition and the facts that describe it."""

    kind: LogKind
    turn: str = ""
    outcome: str = ""
    error: str = ""


@dc.dataclass(frozen=True, slots=True)
class Observation:
    """Describe a journal transition, for example a failed turn finish."""

    occurrence: Occurrence
    evidence: Evidence
    turn: LatestTurn

    @classmethod
    def of(
        cls,
        occurrence: Occurrence,
        turn: LatestTurn,
        *,
        archived: bool,
        message: str,
    ) -> Observation:
        """Read a session's facts, for example at the end of a turn.

        Only a running turn counts as active, so that a later input can be
        recognized as steering it. Free text is bounded.

        Returns
        -------
        Observation
            The transition and the evidence to remember for the next one.
        """
        running = turn.user_turn_id if turn.is_running else ""
        bounded = dc.replace(
            turn, user_turn_id=turn.user_turn_id[:256], error=turn.error[:4096]
        )
        return cls(occurrence, Evidence(archived, message, running), bounded)

    def changes(self, previous: Evidence | None) -> list[Change]:
        """Classify evidence in commit order, retaining both failure facts.

        For example, a failed finish records a turn end and a session error.

        Returns
        -------
        list
            Recognized transitions with their bounded evidence.
        """
        changes = [*self._lifecycle(previous), *self._turn_edges()]
        if previous and self._is_steer(previous):
            changes.append(Change("steer", turn=self.turn.user_turn_id))
        return changes

    def _lifecycle(self, previous: Evidence | None) -> cabc.Iterator[Change]:
        """Report the first observation and an archive, once each.

        Yields
        ------
        Change
            For example, ``Change("create")``.
        """
        if previous is None:
            yield Change("create")
        was_archived = previous is not None and previous.archived
        if self.evidence.archived and not was_archived:
            yield Change("archive")

    def _turn_edges(self) -> list[Change]:
        """Report a turn's start or finish, and its failure separately.

        Returns
        -------
        list
            For example, ``[Change("send", turn="turn-1")]``.
        """
        turn = self.turn
        if self.occurrence == "turn-started":
            return [Change("send", turn=turn.user_turn_id)]
        if self.occurrence != "turn-finished":
            return []
        edges = [Change("turn-end", turn=turn.user_turn_id, outcome=turn.outcome)]
        if turn.has_failed or turn.error:
            edges.append(Change("error", turn=turn.user_turn_id, error=turn.error))
        return edges

    def _is_steer(self, previous: Evidence) -> bool:
        """Infer steering only across a continuous running turn.

        Returns
        -------
        bool
            Whether a known user message changed during that same turn.
        """
        current = self.evidence
        return bool(
            self.occurrence == "catalogue"
            and current.running
            and current.running == previous.running
            and previous.message
            and current.message
            and current.message not in {previous.message, current.running}
        )
