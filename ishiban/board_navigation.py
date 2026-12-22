"""Decide available session operations from ownership and public settings.

Only an explicit peer selector can become a web destination. A private
upstream workspace is a lookup key, never a fallback destination.
"""

import dataclasses as dc
import typing as typ

from ishiban.session_identity import is_native_identity, is_safe_session_id, public_slug
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef

if typ.TYPE_CHECKING:
    import collections.abc as cabc

type Linkability = cabc.Callable[[str, str], bool]
type SourceKey = tuple[str, str]
type ReadOperation = typ.Literal["activity", "agent", "recency", "history"]


@dc.dataclass(frozen=True, slots=True)
class NavigationPolicy:
    """Opt one registered source into navigation via a public workspace slug."""

    public_slug: str


class BoardSources(typ.Protocol):
    """Expose configured public destinations and names of available reads."""

    @property
    def workspace_slug(self) -> str | None:
        """Explicit web selector for the primary, if configured."""
        ...

    @property
    def navigation(self) -> cabc.Mapping[SourceKey, NavigationPolicy]:
        """Peer destinations keyed by provider and upstream workspace."""
        ...

    def operations(self, key: SourceKey) -> tuple[ReadOperation, ...]:
        """Describe installed reads without granting access to their callbacks."""
        ...


@dc.dataclass(frozen=True, slots=True)
class WebDestination:
    """A tab in an explicitly public workspace."""

    slug: str
    external_id: str


@dc.dataclass(frozen=True, slots=True)
class NativeDestination:
    """An exact session identity in the local workspace."""

    workspace_id: str
    external_id: str


@dc.dataclass(frozen=True, slots=True)
class UnboundOwner:
    """No registered owner exists, so no read or destination can be offered."""


@dc.dataclass(frozen=True, slots=True)
class BoundSession:
    """A registered source with independently selected reads and navigation."""

    provider: str
    operations: tuple[ReadOperation | typ.Literal["open"], ...]
    destination: WebDestination | NativeDestination | None


def _destination(
    external_id: str, slug: str | None, workspace: str | None, is_linkable: Linkability
) -> WebDestination | NativeDestination | None:
    """Select a destination from exact identities without constructing a link.

    Returns
    -------
    WebDestination or NativeDestination or None
        For example, a dot can select a web tab but never a native session.
    """
    if not is_safe_session_id(external_id):
        return None
    if (selector := public_slug(slug)) and selector != workspace:
        return WebDestination(selector, external_id)
    if not workspace or not is_native_identity(external_id, workspace):
        return None
    if is_linkable(external_id, workspace):
        return NativeDestination(workspace, external_id)
    return None


def session_access(
    owner: ExternalSessionRef | None,
    workspace_id: str,
    sources: BoardSources,
    is_linkable: Linkability,
) -> BoundSession | UnboundOwner:
    """Keep primary defaults and peer opt-ins confined to the original binding.

    Returns
    -------
    BoundSession or UnboundOwner
        For example, a navigation-only peer has a destination and no reads.
    """
    if owner is None:
        return UnboundOwner()
    key = (owner.provider_instance, owner.upstream_workspace)
    reads: tuple[ReadOperation, ...]
    if key == (LEGACY_PROVIDER, workspace_id):
        reads = ("activity", "agent", "recency", "history")
        destination = _destination(
            owner.external_id, sources.workspace_slug, workspace_id, is_linkable
        )
    else:
        reads = sources.operations(key)
        policy = sources.navigation.get(key)
        destination = (
            _destination(owner.external_id, policy.public_slug, None, is_linkable)
            if policy
            else None
        )
    return BoundSession(
        owner.provider_instance,
        (*reads, "open") if destination else reads,
        destination,
    )


@dc.dataclass(frozen=True, slots=True)
class FamilyTarget:
    """The root identity and selected tab that share one provider scope."""

    root_id: str
    tab: NativeDestination | WebDestination


def _open_target(
    session: BoundSession | None,
) -> NativeDestination | WebDestination | None:
    """Require positive permission even when a route is present.

    Returns
    -------
    NativeDestination or WebDestination or None
        For example, a read-only session has no openable target.
    """
    if session and "open" in session.operations:
        return session.destination
    return None


def pair_destinations(
    root: BoundSession | None, tab: BoundSession | None, workspace_id: str
) -> FamilyTarget | None:
    """Constrain a requested tab to its parent's provider and workspace.

    Returns
    -------
    FamilyTarget or None
        For example, two providers sharing a web slug cannot share a tab.
        Both native identities must belong to the local workspace.
    """
    if not root or not tab:
        return None
    if root.provider != tab.provider:
        return None
    match _open_target(root), _open_target(tab):
        case WebDestination(slug, root_id), WebDestination() as target if (
            slug == target.slug
        ):
            return FamilyTarget(root_id, target)
        case NativeDestination(workspace, root_id), NativeDestination() as target if (
            workspace == target.workspace_id == workspace_id
        ):
            return FamilyTarget(root_id, target)
        case _:
            return None
