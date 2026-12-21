"""Verify ownership decisions before public session serialization."""

from unittest import mock

import pytest

from ishiban.api_readers import ApiReaders
from ishiban.board_navigation import (
    BoundSession,
    NavigationPolicy,
    UnboundOwner,
    WebDestination,
    session_access,
)
from ishiban.public_projection import public_board_session
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef


def test_unbound_overrides_stale_projection() -> None:
    """Only the wire encoder gives an absent owner a public label."""
    decision = session_access(None, "w1", ApiReaders(workspace_slug="team"))
    assert isinstance(decision, UnboundOwner), "Use an explicit absent owner."
    row = public_board_session(
        {
            "providerInstance": LEGACY_PROVIDER,
            "supportedActions": ["open"],
            "navigation": {"workspace": "private"},
        },
        decision,
    )
    assert row["providerInstance"] == "unbound:", "Keep the existing wire label."
    assert row["isPrimarySource"] is False, "Do not inherit the stored provider."
    assert row["supportedActions"] == [], "An unowned session cannot be opened."
    assert row["navigation"] is None, "Discard any stale target."


@pytest.mark.parametrize("key", [("peer", "elsewhere"), ("other", "private")])
def test_navigation_requires_exact_owner(key: tuple[str, str]) -> None:
    """Each half of the private source key constrains the public selector."""
    owner = ExternalSessionRef("peer", "private", "s1")
    readers = ApiReaders(
        providers={("peer", "private"): ReadCapabilities(agent=mock.AsyncMock())},
        navigation={key: NavigationPolicy("team")},
    )
    assert session_access(owner, "w1", readers) == BoundSession(
        "peer", ("agent",), None
    ), "A read grant alone cannot disclose a workspace."


def test_navigation_without_read_ports() -> None:
    """A source can offer public links independently of on-demand operations."""
    owner = ExternalSessionRef("peer", "private", "s1")
    readers = ApiReaders(navigation={("peer", "private"): NavigationPolicy("team")})
    assert session_access(owner, "w1", readers) == BoundSession(
        "peer", (), WebDestination("team", "s1")
    ), "Only the explicitly public workspace can appear in the target."
