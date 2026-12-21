"""Check board decisions independently of the journal and HTTP transport."""

import dataclasses as dc
import typing as typ

import pytest

from ishiban.board_health import (
    AggregateState,
    BoardHealth,
    Connectivity,
    Freshness,
    SourceStatus,
)
from ishiban.health_projection import board_health
from ishiban.public_projection import public_provider_name
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    from ishiban.source_health import HealthState

_PRIMARY = SourceStatus(
    provider_instance=LEGACY_PROVIDER,
    state="following",
    generation=3,
    last_received_at="2026-12-19T01:35:00Z",
    has_diagnostic=False,
)


@pytest.mark.parametrize(
    ("phase", "connection", "freshness"),
    [
        ("following", Connectivity.ONLINE, Freshness.CURRENT),
        ("connecting", Connectivity.CONNECTING, Freshness.STALE),
        ("catalogue_ready", Connectivity.CONNECTING, Freshness.STALE),
        ("stopped", Connectivity.OFFLINE, Freshness.STALE),
        ("disconnected", Connectivity.OFFLINE, Freshness.STALE),
        ("disabled", Connectivity.OFFLINE, Freshness.STALE),
        ("error", Connectivity.OFFLINE, Freshness.STALE),
    ],
)
def test_receipt_is_independent_of_phase(
    phase: HealthState, connection: Connectivity, freshness: Freshness
) -> None:
    """Even a following observer cannot imply an unobserved receipt."""
    source = dc.replace(_PRIMARY, state=phase)
    assert source.connectivity is connection, "Classify the observer by phase."
    assert source.freshness is freshness, "Classify retained evidence separately."
    unseen = dc.replace(source, last_received_at=None)
    assert unseen.connectivity is connection, "A missing receipt preserves the phase."
    assert unseen.freshness is Freshness.UNKNOWN, "Do not infer a receipt."


@pytest.mark.parametrize(
    ("local", "remote", "diagnostic", "expected"),
    [
        ("following", "following", False, AggregateState.HEALTHY),
        ("following", "following", True, AggregateState.DEGRADED),
        ("catalogue_ready", "connecting", True, AggregateState.CONNECTING),
        ("disabled", "error", True, AggregateState.OFFLINE),
        ("disconnected", "following", False, AggregateState.DEGRADED),
        ("connecting", "stopped", False, AggregateState.DEGRADED),
    ],
)
def test_aggregate_is_independent_of_source_order(
    local: HealthState,
    remote: HealthState,
    *,
    diagnostic: bool,
    expected: AggregateState,
) -> None:
    """A peer may degrade aggregate health without changing primary connectivity."""
    first = dc.replace(_PRIMARY, state=local)
    second = dc.replace(
        _PRIMARY, provider_instance="peer", state=remote, has_diagnostic=diagnostic
    )
    assert BoardHealth(first, (second,)).aggregate_state is expected, "Include peers."
    assert BoardHealth(second, (first,)).aggregate_state is expected, "Ignore order."


def test_health_projection_redacts_private_fields_without_mutating_input() -> None:
    """Only the public alias and a bounded diagnostic survive the adapter."""
    peer = {
        "providerInstance": "private.example",
        "generation": 2,
        "state": "disabled",
        "lastReceivedAt": _PRIMARY.last_received_at,
        "lastError": "private diagnostic",
    }
    before = dict(peer)
    public = board_health({
        "state": "following",
        "generation": 3,
        "lastReceivedAt": None,
        "lastError": None,
        "sources": [peer],
    })
    assert peer == before, "Leave the replay row untouched."
    assert public["aggregateState"] == "degraded", "Include the disabled peer."
    assert "private" not in repr(public), "Never publish raw errors or addresses."
    expected_peer = {
        **before,
        "providerInstance": public_provider_name("private.example"),
        "lastError": "Source reported a diagnostic.",
        "sourceFreshness": "stale",
        "connectivity": "offline",
    }
    assert public["sources"] == [expected_peer], "Expose only bounded evidence."
