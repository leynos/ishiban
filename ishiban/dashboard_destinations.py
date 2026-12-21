"""Resolve export links from public navigation capabilities and legacy snapshots."""

from ishiban.board_navigation import (
    BoundSession,
    NativeDestination,
    WebDestination,
    pair_destinations,
)
from ishiban.dashboard_families import resolve_lody_url
from ishiban.session_identity import public_slug


def _route(session: dict[str, object]) -> BoundSession | None:
    """Decode the published scope and the navigation grant independently.

    Returns
    -------
    BoundSession or None
        For example, a missing provider cannot establish a route identity.
    """
    actions = session.get("supportedActions")
    provider = session.get("providerInstance")
    if not isinstance(actions, list):
        return None
    if not isinstance(provider, str) or not provider:
        return None
    destination = _destination(session.get("navigation"))
    return BoundSession(provider, ("open",) if "open" in actions else (), destination)


def _destination(raw: object) -> WebDestination | NativeDestination | None:
    """Validate the public route fields independently of family membership.

    Returns
    -------
    WebDestination or NativeDestination or None
        For example, unknown kinds do not become native links.
    """
    match raw:
        case {
            "kind": kind,
            "workspace": str() as workspace,
            "externalId": str() as key,
        } if key:
            if kind == "lody-web" and public_slug(workspace):
                return WebDestination(workspace, key)
            if kind == "lody-native":
                return NativeDestination(workspace, key)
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
    pair = pair_destinations(_route(context), _route(activity), workspace_id)
    if pair is None:
        return None
    if isinstance(pair.tab, WebDestination):
        # An explicit peer slug can equal the local workspace ID.
        return resolve_lody_url(pair.root_id, pair.tab.external_id, "", pair.tab.slug)
    return resolve_lody_url(
        pair.root_id, pair.tab.external_id, pair.tab.workspace_id, None
    )
