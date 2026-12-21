"""Derive board connectivity and evidence freshness from immutable source facts.

Readiness is local to a source. A following peer cannot promote a stopped
primary, and a source that has never received evidence has no freshness yet.
The projection adapter owns public labels, redaction and field spelling.
"""

import dataclasses as dc
import enum
import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.source_health import HealthState


class Connectivity(enum.Enum):
    """Describe an observer independently of its retained evidence."""

    ONLINE = enum.auto()
    CONNECTING = enum.auto()
    OFFLINE = enum.auto()


class Freshness(enum.Enum):
    """Describe what the last receipt establishes for the current phase."""

    CURRENT = enum.auto()
    STALE = enum.auto()
    UNKNOWN = enum.auto()


class AggregateState(enum.Enum):
    """Summarize source availability without changing any individual phase."""

    HEALTHY = enum.auto()
    CONNECTING = enum.auto()
    DEGRADED = enum.auto()
    OFFLINE = enum.auto()


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SourceStatus:
    """Describe one observation source without retaining diagnostic text."""

    provider_instance: str
    state: HealthState
    generation: int
    last_received_at: str | None
    has_diagnostic: bool

    @property
    def connectivity(self) -> Connectivity:
        """Only a following observer is online, even after catalogue readiness."""
        match self.state:
            case "following":
                return Connectivity.ONLINE
            case "connecting" | "catalogue_ready":
                return Connectivity.CONNECTING
            case _:
                return Connectivity.OFFLINE

    @property
    def freshness(self) -> Freshness:
        """Retained evidence becomes stale on disconnect and stays unknown if absent."""
        if self.last_received_at is None:
            return Freshness.UNKNOWN
        if self.connectivity is Connectivity.ONLINE:
            return Freshness.CURRENT
        return Freshness.STALE


@dc.dataclass(frozen=True, slots=True)
class BoardHealth:
    """Keep the primary distinct even when peers are the only online sources."""

    primary: SourceStatus
    peers: tuple[SourceStatus, ...] = ()

    @property
    def aggregate_state(self) -> AggregateState:
        """Mixed connectivity or an online diagnostic degrades the board."""
        sources = (self.primary, *self.peers)
        states = {source.connectivity for source in sources}
        if states == {Connectivity.OFFLINE}:
            return AggregateState.OFFLINE
        if states == {Connectivity.CONNECTING}:
            return AggregateState.CONNECTING
        if states == {Connectivity.ONLINE} and not any(
            source.has_diagnostic for source in sources
        ):
            return AggregateState.HEALTHY
        return AggregateState.DEGRADED
