"""Adapt stored snapshot and replay health to the same public board shape.

Only this boundary interprets legacy field names and exposes public aliases.
The board receives a diagnostic flag so raw errors cannot reach its policies.
"""

import msgspec

from ishiban.board_health import BoardHealth, SourceStatus
from ishiban.public_projection import public_provider_name
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.source_health import HealthState

type View = dict[str, object]


class _StoredHealth(msgspec.Struct, rename="camel", frozen=True):
    """Read only the shared health fields from an existing journal projection."""

    state: HealthState
    generation: int
    last_received_at: str | None
    last_error: str | None

    def status(self, instance: str) -> SourceStatus:
        """Drop private error details before evaluating board policy.

        Returns
        -------
        SourceStatus
            For example, an empty diagnostic counts as absent.
        """
        return SourceStatus(
            provider_instance=instance,
            state=self.state,
            generation=self.generation,
            last_received_at=self.last_received_at,
            has_diagnostic=bool(self.last_error),
        )


class _StoredPeer(_StoredHealth, rename="camel", frozen=True):
    """Require an explicit identity for every secondary source."""

    provider_instance: str


class _StoredCollector(_StoredHealth, frozen=True):
    """Legacy single-source rows omit the peer collection entirely."""

    sources: tuple[_StoredPeer, ...] = ()


def _public_status(source: SourceStatus) -> View:
    """Render public health without copying raw provider addresses or errors.

    Returns
    -------
    View
        For example, a source with no receipt exposes unknown freshness.
    """
    return {
        "providerInstance": public_provider_name(source.provider_instance),
        "state": source.state,
        "generation": source.generation,
        "lastReceivedAt": source.last_received_at,
        "lastError": "Source reported a diagnostic." if source.has_diagnostic else None,
        "connectivity": source.connectivity.name.lower(),
        "sourceFreshness": source.freshness.name.lower(),
    }


def board_health(collector: View) -> View:
    """Publish the same source status for a snapshot and a replayed health row.

    Returns
    -------
    View
        For example, a legacy snapshot retains its primary fields without
        an empty secondary collection.

    Notes
    -----
    Malformed journal health records propagate msgspec.ValidationError.
    """
    stored = msgspec.convert(collector, type=_StoredCollector)
    health = BoardHealth(
        stored.status(LEGACY_PROVIDER),
        tuple(peer.status(peer.provider_instance) for peer in stored.sources),
    )
    primary = _public_status(health.primary)
    if health.peers:
        primary["sources"] = [_public_status(peer) for peer in health.peers]
    primary["aggregateState"] = health.aggregate_state.name.lower()
    return primary
