"""Interpret local observations without claiming unobserved Lody commands."""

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


class LogEntry(typ.TypedDict):
    """Expose only the bounded facts shown in a timeline row."""

    id: int
    sessionId: str
    recorded: str
    kind: typ.Literal["create", "archive", "send", "steer", "turn-end", "error"]
    title: str
    detail: str
    repository: str
    config: str


class LogPage(typ.TypedDict):
    """Bind an exclusive continuation and its entries to a workspace."""

    workspaceId: str
    indexedThrough: int
    entries: list[LogEntry]
    next: int | None
    repositories: typ.NotRequired[list[str]]
    configs: typ.NotRequired[list[str]]


class LogIndexer(typ.Protocol):
    """Advance the local mirror independently of the read port."""

    async def collect_batch(self) -> bool:
        """Return whether another batch awaits immediate processing."""
        ...


class EventLog(typ.Protocol):
    """Read one workspace's mirror independently of board subscriptions."""

    async def page(self, query: LogQuery) -> LogPage:
        """Return a page from the latest committed index checkpoint."""
        ...


@dc.dataclass(frozen=True, slots=True)
class Evidence:
    """Remember only the state needed to recognize observation edges."""

    archived: bool = False
    message: str = ""
    running: str = ""


@dc.dataclass(frozen=True, slots=True)
class Observation:
    """Describe a journal transition, for example a failed turn finish."""

    event: str
    evidence: Evidence
    turn: str
    outcome: str
    error: str

    def changes(self, previous: Evidence | None) -> list[tuple[str, str]]:
        """Classify evidence in commit order, retaining both failure facts.

        For example, a failed finish records a turn end and a session error.

        Returns
        -------
        list
            Event names and their bounded, human-readable evidence.
        """
        changes = [*self._lifecycle(previous), *self._turn_edges()]
        if previous and self._is_steer(previous):
            running = self.evidence.running
            changes.append(("steer", f"New input during turn · {running}"))
        return changes

    def _lifecycle(self, previous: Evidence | None) -> cabc.Iterator[tuple[str, str]]:
        """Report the first observation and an archive, once each.

        Yields
        ------
        tuple of str
            For example, ``("create", "First observed")``.
        """
        if previous is None:
            yield "create", "First observed"
        was_archived = previous is not None and previous.archived
        if self.evidence.archived and not was_archived:
            yield "archive", "Observed archived"

    def _turn_edges(self) -> list[tuple[str, str]]:
        """Report a turn's start or finish, and its failure separately.

        Returns
        -------
        list
            For example, ``[("send", "Turn started · turn-1")]``.
        """
        if self.event == "turn.started":
            return [("send", f"Turn started · {self.turn}")]
        if self.event != "turn.finished":
            return []
        edges = [("turn-end", f"{self.outcome} · {self.turn}")]
        if self.outcome == "failed" or self.error:
            edges.append(("error", self.error or f"Failed turn · {self.turn}"))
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
            self.event == "catalogue.changed"
            and current.running
            and current.running == previous.running
            and previous.message
            and current.message
            and current.message not in {previous.message, current.running}
        )
