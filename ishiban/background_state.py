"""Own automation, schedule and native-background session membership.

``ishiban.background_tasks`` produces the ``BackgroundTaskLookup`` values
consumed here, and the tracker commits the ``ScheduleScan`` checkpoint those
reads propose. ``ishiban.collector`` and ``ishiban.live_background_probe``
update the tracker. ``ishiban.storage.background_sources`` hydrates it from
stored projection rows.

The tracker emits the bounded, identity-free availability and membership
transitions required by
[ADR 0011](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md).
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.background_schedule_policy import ScheduleScan

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = diagnostics.get_logger("ishiban.background_state")
BACKGROUND_SOURCES = frozenset({"automation", "schedule", "native_background"})


@dc.dataclass(frozen=True, slots=True)
class BackgroundTaskLookup:
    """Carry active background-task IDs and per-source availability."""

    automation_sessions: frozenset[str] = frozenset()
    schedule_sessions: frozenset[str] = frozenset()
    automation_available: bool = False
    schedule_available: bool = False
    # The proposed replacement checkpoint for the owning tracker to commit.
    schedule_scan: ScheduleScan | None = None


def background_sources_for(
    session_id: str,
    *,
    automation_sessions: cabc.Set[str],
    schedule_sessions: cabc.Set[str],
    native_background_sessions: cabc.Set[str] = frozenset(),
) -> list[str]:
    """Return sorted labels for a session's confirmed background sources.

    Returns
    -------
    list[str]
        Recognized source labels in stable presentation order.

    Examples
    --------
    >>> background_sources_for(
    ...     "s1", automation_sessions={"s1"}, schedule_sessions=set()
    ... )
    ['automation']
    """
    sources: list[str] = []
    if session_id in automation_sessions:
        sources.append("automation")
    if session_id in schedule_sessions:
        sources.append("schedule")
    if session_id in native_background_sessions:
        sources.append("native_background")
    return sources


class BackgroundTaskTracker:
    """Retain available source sets while failed probes preserve prior evidence.

    The tracker is the owning command for schedule progress: it commits the
    proposed ``ScheduleScan`` checkpoint that a read returns, so reads stay
    queries over caller-retained state.
    """

    def __init__(self) -> None:
        """Start with no known source memberships or read availability."""
        self.automation_sessions: frozenset[str] = frozenset()
        self.schedule_sessions: frozenset[str] = frozenset()
        self.schedule_scan = ScheduleScan()
        self._native_background_sessions: set[str] = set()
        self.is_hydrated = False
        self._source_availability: dict[str, bool] = {}

    def hydrate_from_sources(
        self, sources_by_session: cabc.Iterable[tuple[str, frozenset[str]]]
    ) -> None:
        """Seed retained source memberships once from validated storage facts.

        ``sources_by_session`` must carry only labels from ``BACKGROUND_SOURCES``;
        the storage adapter validates saved rows before calling this method.
        """
        if self.is_hydrated:
            return
        for session_id, sources in sources_by_session:
            if "automation" in sources:
                self.automation_sessions |= {session_id}
            if "schedule" in sources:
                self.schedule_sessions |= {session_id}
            if "native_background" in sources:
                self._native_background_sessions.add(session_id)
        self.is_hydrated = True

    @property
    def native_background_sessions(self) -> frozenset[str]:
        """Confirmed machine work held outside a turn.

        Returns
        -------
        frozenset[str]
            Active native-background session IDs.
        """
        return frozenset(self._native_background_sessions)

    def update(self, lookup: BackgroundTaskLookup | None) -> None:
        """Replace available source sets while retaining unavailable sources."""
        if lookup is None:
            return
        if lookup.schedule_scan is not None:
            self.schedule_scan = lookup.schedule_scan
        for source, available in (
            ("automation", lookup.automation_available),
            ("schedule", lookup.schedule_available),
        ):
            if self._source_availability.get(source, available) and not available:
                LOGGER.warning(f"Background source unavailable category={source}")
            self._source_availability[source] = available
        if lookup.automation_available:
            self.automation_sessions = lookup.automation_sessions
        if lookup.schedule_available:
            self.schedule_sessions = lookup.schedule_sessions

    def update_native_background(self, session_id: str, *, is_active: bool) -> bool:
        """Update native membership and report whether it changed.

        Returns
        -------
        bool
            ``True`` only when membership changed.
        """
        was_active = session_id in self._native_background_sessions
        if is_active == was_active:
            return False
        if is_active:
            self._native_background_sessions.add(session_id)
        else:
            self._native_background_sessions.discard(session_id)
        LOGGER.info(
            "Native background membership changed "
            f"count={len(self._native_background_sessions)}"
        )
        return True

    def sources_for(self, session_id: str) -> list[str]:
        """Return source labels for one session without reading external state.

        Returns
        -------
        list[str]
            Current labels in stable order.
        """
        return background_sources_for(
            session_id,
            automation_sessions=self.automation_sessions,
            schedule_sessions=self.schedule_sessions,
            native_background_sessions=self._native_background_sessions,
        )
