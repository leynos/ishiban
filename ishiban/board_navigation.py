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

type SourceKey = tuple[str, str]
type ReadOperation = typ.Literal["activity", "agent", "recency"]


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
    operations: tuple[ReadOperation, ...]
    destination: WebDestination | NativeDestination | None


def _destination(
    external_id: str, slug: str | None, workspace: str | None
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
    if workspace and is_native_identity(external_id, workspace):
        return NativeDestination(workspace, external_id)
    return None


def session_access(
    owner: ExternalSessionRef | None, workspace_id: str, sources: BoardSources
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
    if key == (LEGACY_PROVIDER, workspace_id):
        return BoundSession(
            owner.provider_instance,
            ("activity", "agent", "recency"),
            _destination(owner.external_id, sources.workspace_slug, workspace_id),
        )
    policy = sources.navigation.get(key)
    return BoundSession(
        owner.provider_instance,
        sources.operations(key),
        _destination(owner.external_id, policy.public_slug, None) if policy else None,
    )
