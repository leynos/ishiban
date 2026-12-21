"""Select a collector identity and decide whether it can own the workspace.

A selector can change without changing the underlying workspace. Only the
verified workspace ID determines whether the prior identity can be replaced.
"""

import dataclasses as dc


@dc.dataclass(frozen=True, slots=True)
class WorkspaceIdentity:
    """A workspace ID paired with the selector used for discovery."""

    workspace_id: str
    selector: str


@dc.dataclass(frozen=True, slots=True)
class AcceptedWorkspace:
    """The first identity or a new selector for the same workspace."""

    identity: WorkspaceIdentity


@dc.dataclass(frozen=True, slots=True)
class WorkspaceConflict:
    """Both sides of a denied change of workspace ownership."""

    saved: WorkspaceIdentity
    requested: WorkspaceIdentity


def decide_workspace(
    saved: WorkspaceIdentity | None, requested: WorkspaceIdentity
) -> AcceptedWorkspace | WorkspaceConflict:
    """Decide whether the requested identity can replace the saved one.

    Returns
    -------
    AcceptedWorkspace or WorkspaceConflict
        For example, a renamed selector for the same ID remains acceptable.
    """
    if saved is not None and saved.workspace_id != requested.workspace_id:
        return WorkspaceConflict(saved, requested)
    return AcceptedWorkspace(requested)


def needs_saved_identity(explicit: str | None, *, has_peers: bool) -> bool:
    """Decide whether to consult the marker before primary discovery.

    Returns
    -------
    bool
        For example, a verified ID lets peers start without discovery.
    """
    return has_peers and explicit is None


def saved_collector_identity(
    saved: WorkspaceIdentity | None,
    selector: str,
    explicit: str | None,
    *,
    has_peers: bool,
) -> str | None:
    """Select an explicit identity or a matching saved multi-source identity.

    Returns
    -------
    str or None
        For example, a single-source startup still discovers its workspace.
    """
    if not needs_saved_identity(explicit, has_peers=has_peers):
        return explicit
    return saved.workspace_id if saved and saved.selector == selector else None
