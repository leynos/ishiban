"""Check startup and publication decisions without a state directory."""

import pytest

from ishiban.workspace_identity import (
    AcceptedWorkspace,
    WorkspaceConflict,
    WorkspaceIdentity,
    decide_workspace,
    needs_saved_identity,
    saved_collector_identity,
)


@pytest.mark.parametrize(
    ("selector", "explicit", "has_peers", "expected"),
    [
        ("same", "verified", True, "verified"),
        ("other", "verified", False, "verified"),
        ("same", None, False, None),
        ("same", None, True, "saved"),
        ("other", None, True, None),
    ],
)
def test_saved_identity_selection(
    selector: str, explicit: str | None, *, has_peers: bool, expected: str | None
) -> None:
    """Only a matching multi-source restart may reuse an unverified marker."""
    saved = WorkspaceIdentity("saved", "same")
    actual = saved_collector_identity(saved, selector, explicit, has_peers=has_peers)
    assert actual == expected, "Prefer verified IDs, then eligible saved identities."


@pytest.mark.parametrize(
    ("explicit", "has_peers", "expected"),
    [
        (None, False, False),
        (None, True, True),
        ("w1", False, False),
        ("w1", True, False),
    ],
)
def test_early_marker_lookup(
    explicit: str | None, *, has_peers: bool, expected: bool
) -> None:
    """Only a peer restart without a verified ID needs an early marker read."""
    decision = needs_saved_identity(explicit, has_peers=has_peers)
    assert decision is expected, "Avoid reading the marker twice on ordinary startup."


def test_missing_identity_requires_discovery() -> None:
    """A peer cannot supply the workspace identity on the first run."""
    identity = saved_collector_identity(None, "same", None, has_peers=True)
    assert identity is None, "First use still requires primary discovery."


@pytest.mark.parametrize(
    ("saved_id", "has_conflict"),
    [(None, False), ("w1", False), ("w2", True)],
)
def test_marker_conflicts_depend_on_identity(
    saved_id: str | None, *, has_conflict: bool
) -> None:
    """Changing the selector alone must never invalidate a workspace."""
    saved = WorkspaceIdentity(saved_id, "old") if saved_id else None
    requested = WorkspaceIdentity("w1", "new")
    decision = decide_workspace(saved, requested)
    if has_conflict:
        assert saved is not None, "A conflict requires an existing workspace."
        assert decision == WorkspaceConflict(saved, requested), (
            "Preserve both identities so the caller can explain the refusal."
        )
    else:
        assert decision == AcceptedWorkspace(requested), "Use the new selector."
