"""Compose public board facts without consulting providers or changing evidence."""

import dataclasses as dc
import re
import typing as typ

from ishiban.domain import StorageUnavailableError
from ishiban.public_projection import (
    native_lody_url,
    public_provider_name,
    public_session,
)
from ishiban.session_identity import is_safe_session_id
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.source_policy import owns_collector

if typ.TYPE_CHECKING:
    from ishiban.session_reads import ProviderReaders, ReadCapabilities
    from ishiban.session_registry import SessionRegistry

type View = dict[str, object]
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class BoardSources(typ.Protocol):
    """Describe configured destinations without giving the board a reader factory."""

    @property
    def workspace_slug(self) -> str | None:
        """Select the primary public destination.

        Returns
        -------
        str or None
            For example, a local configuration may have no public slug.
        """
        ...

    @property
    def providers(self) -> ProviderReaders:
        """Describe each configured peer's supported operations.

        Returns
        -------
        ProviderReaders
            For example, an absent peer offers no live actions.
        """
        ...


def _source_status(instance: str, source: View) -> View:
    """Separate observation connectivity from the age of retained evidence.

    Returns
    -------
    View
        For example, a disconnected observer can still have a last receipt.
    """
    state = source["state"]
    match state:
        case "following":
            connectivity = "online"
        case "connecting" | "catalogue_ready":
            connectivity = "connecting"
        case _:
            connectivity = "offline"
    freshness = "current" if connectivity == "online" else "stale"
    if source["lastReceivedAt"] is None:
        freshness = "unknown"
    return {
        "providerInstance": public_provider_name(instance),
        "state": state,
        "generation": source["generation"],
        "lastReceivedAt": source["lastReceivedAt"],
        "lastError": "Source reported a diagnostic." if source["lastError"] else None,
        "connectivity": connectivity,
        "sourceFreshness": freshness,
    }


def _aggregate(sources: list[View]) -> str:
    """Summarize the observed phases without promoting the primary source.

    Returns
    -------
    str
        For example, an online peer and an offline primary mean degraded.
    """
    states = {source["connectivity"] for source in sources}
    if states == {"online"}:
        return (
            "healthy"
            if not any(source["lastError"] for source in sources)
            else "degraded"
        )
    if states == {"offline"}:
        return "offline"
    return "connecting" if states == {"connecting"} else "degraded"


def board_health(collector: View) -> View:
    """Publish the same source status for a snapshot and a replayed health row.

    Returns
    -------
    View
        For example, retain the primary fields and group secondary phases by ID.
    """
    primary = _source_status(LEGACY_PROVIDER, collector)
    others = [
        _source_status(str(source["providerInstance"]), source)
        for source in typ.cast("list[View]", collector.get("sources", []))
    ]
    if others:
        primary["sources"] = others
    primary["aggregateState"] = _aggregate([primary, *others])
    return primary


def public_slug(slug: str | None) -> str | None:
    """Validate the public web selector without exposing a private address.

    Returns
    -------
    str or None
        For example, 'team-one' selects a web route but a URL never does.
    """
    return slug if slug and _SLUG.fullmatch(slug) else None


def _destination(
    external_id: str, slug: str | None, workspace: str | None
) -> View | None:
    """Return structured route components instead of accepting arbitrary URLs.

    Returns
    -------
    View or None
        For example, a dot can select a web tab but never a native session.
    """
    if not is_safe_session_id(external_id):
        return None
    if public_slug(slug) and slug != workspace:
        return {"kind": "lody-web", "workspace": slug, "externalId": external_id}
    if workspace and native_lody_url(external_id, workspace):
        return {
            "kind": "lody-native",
            "workspace": workspace,
            "externalId": external_id,
        }
    return None


def _operations(ports: ReadCapabilities) -> list[str]:
    """Enumerate installed operations without invoking a reader.

    Returns
    -------
    list[str]
        For example, a catalogue-only adapter offers no on-demand reads.
    """
    return [
        name
        for name, read in (
            ("activity", ports.activity),
            ("agent", ports.agent),
            ("recency", ports.recency),
        )
        if read is not None
    ]


@dc.dataclass(frozen=True, slots=True)
class BoardQueries:
    """Project capabilities from each immutable owner, independent of its phase."""

    workspace_id: str
    registry: SessionRegistry
    sources: BoardSources

    async def snapshot(self, snapshot: View) -> View:
        """Shape a single activity snapshot for the browser and dashboard export.

        Returns
        -------
        View
            For example, both surfaces publish the same sanitized diagnostics.

        Raises
        ------
        StorageUnavailableError
            If snapshot owners cannot be read.

        Notes
        -----
        Failure leaves the supplied snapshot unchanged.
        """
        try:
            sessions = await self.sessions(typ.cast("list[View]", snapshot["sessions"]))
        except StorageUnavailableError as error:
            error.add_note("operation=board.snapshot")
            raise
        result = {
            **snapshot,
            "sessions": sessions,
            "collector": board_health(typ.cast("View", snapshot["collector"])),
        }
        if slug := public_slug(self.sources.workspace_slug):
            result["workspaceSlug"] = slug
        return result

    async def sessions(self, projections: list[View]) -> list[View]:
        """Resolve one batch of public session projections.

        Returns
        -------
        list[View]
            For example, two identical external IDs retain distinct public keys.

        Raises
        ------
        StorageUnavailableError
            If any owner batch fails.

        Notes
        -----
        Only missing owners appear unbound. No partial batch is returned.
        """
        session_ids = {str(row["sessionId"]) for row in projections}
        try:
            owners = await self.registry.owners(session_ids)
        except StorageUnavailableError as error:
            error.add_note("operation=board.sessions")
            raise
        return [
            self._session(row, owners.get(str(row["sessionId"]))) for row in projections
        ]

    def _session(self, row: View, owner: ExternalSessionRef | None) -> View:
        """Leave unsupported actions absent when no reader is configured.

        Returns
        -------
        View
            For example, an observer-only owner has no implicit Lody link.
        """
        actions, target = self._actions(owner)
        if target:
            actions.append("open")
        return {
            **public_session(row),
            "isPrimarySource": owner is not None
            and owns_collector(owner.provider_instance),
            "providerInstance": public_provider_name(owner.provider_instance)
            if owner
            else "unbound:",
            "supportedActions": actions,
            "navigation": target,
        }

    def _actions(
        self, owner: ExternalSessionRef | None
    ) -> tuple[list[str], View | None]:
        """Restrict web destinations to explicitly public workspace selectors.

        Returns
        -------
        tuple
            For example, a private upstream workspace never becomes a URL.
        """
        if owner is None:
            return [], None
        key = (owner.provider_instance, owner.upstream_workspace)
        if key == (LEGACY_PROVIDER, self.workspace_id):
            target = _destination(
                owner.external_id, self.sources.workspace_slug, self.workspace_id
            )
            return ["activity", "agent", "recency"], target
        ports = self.sources.providers.get(key)
        if ports is None:
            return [], None
        return _operations(ports), _destination(
            owner.external_id, ports.public_lody_slug, None
        )
