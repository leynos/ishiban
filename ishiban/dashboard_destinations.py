"""Resolve export links from public navigation capabilities and legacy snapshots."""

import typing as typ

from ishiban.dashboard_families import resolve_lody_url
from ishiban.session_identity import public_slug


class _Route(typ.NamedTuple):
    """One validated provider destination from the public board query."""

    provider: str
    kind: str
    workspace: str
    external_id: str

    def destination(self, tab: _Route, workspace_id: str) -> str | None:
        """Allow the selected tab only within this route's original scope.

        Returns
        -------
        str or None
            For example, two providers can publish the same web slug safely.
        """
        if self.scope != tab.scope:
            return None
        if self.kind == "lody-web" and public_slug(self.workspace):
            # An explicit peer slug can equal the local workspace ID.
            return resolve_lody_url(
                self.external_id, tab.external_id, "", self.workspace
            )
        if self.kind == "lody-native" and self.workspace == workspace_id:
            return resolve_lody_url(
                self.external_id, tab.external_id, workspace_id, None
            )
        return None

    @property
    def scope(self) -> tuple[str, str, str]:
        """Identify a destination independently of the chosen tab.

        Returns
        -------
        tuple[str, str, str]
            For example, native and web tabs occupy distinct scopes.
        """
        return self.provider, self.kind, self.workspace


def _route(session: dict[str, object]) -> _Route | None:
    """Read an explicitly enabled destination.

    Returns
    -------
    _Route or None
        For example, an observer without the open operation has no route.
    """
    actions = session.get("supportedActions")
    if not isinstance(actions, list) or "open" not in actions:
        return None
    provider = session.get("providerInstance")
    if not isinstance(provider, str) or not provider:
        return None
    match session.get("navigation"):
        case {
            "kind": str() as kind,
            "workspace": str() as workspace,
            "externalId": str() as key,
        }:
            # Only the chosen path segment is subject to URL normalization.
            if key:
                return _Route(provider, kind, workspace, key)
    return None


def family_destination(
    context: dict[str, object],
    activity: dict[str, object],
    workspace_id: str,
    workspace_slug: str | None,
) -> str | None:
    """Keep public family keys separate from external route components.

    Returns
    -------
    str or None
        For example, tabs on different providers cannot share a Lody route.
    """
    fields = {"navigation", "supportedActions", "providerInstance"}
    if fields.isdisjoint(context) and fields.isdisjoint(activity):
        return resolve_lody_url(
            str(context["sessionId"]),
            str(activity["sessionId"]),
            workspace_id,
            workspace_slug,
        )
    root, tab = _route(context), _route(activity)
    if root is None or tab is None:
        return None
    return root.destination(tab, workspace_id)
