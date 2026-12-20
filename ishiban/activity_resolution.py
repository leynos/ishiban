"""Apply live evidence to cached projections without advancing the journal.

query_activity reads through SessionReads without writing. The application
service resolve_and_remember_activity saves fresh evidence and propagates
MissingSessionError for absent projections. Batch handlers use
restore_cached_activities to preserve input order when reusing sidecar hits.
"""

import dataclasses as dc
import time
import typing as typ

from ishiban.session_reads import ReadStatus
from ishiban.storage.projections import apply_observation

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store


type RestoreActivity = cabc.Callable[
    [list[dict[str, object]]], cabc.Awaitable[list[dict[str, object]]]
]


class MissingSessionError(LookupError):
    """The requested public session has no projection."""


@dc.dataclass(frozen=True, slots=True)
class ActivityResolutionOptions:
    """Control one activity resolution without changing shared cache ownership.

    For example, a test can supply an epoch nanosecond clock while production
    routes use the current wall clock after a valid observer read.
    """

    include_known: bool = False
    clock_ns: cabc.Callable[[], int] | None = None

    def observed_at_ms(self) -> int:
        """Stamp accepted evidence with whole epoch milliseconds.

        Returns
        -------
        int
            Epoch milliseconds, truncating any submillisecond remainder.
        """
        clock_ns = time.time_ns if self.clock_ns is None else self.clock_ns
        return clock_ns() // 1_000_000


_DEFAULT_ACTIVITY_RESOLUTION_OPTIONS = ActivityResolutionOptions()


@dc.dataclass(frozen=True, slots=True)
class ActivityResolution:
    """Keep the live outcome until the HTTP adapter selects its response.

    A known or cached projection needs no owner read, so its status is absent.
    A rejected sidecar write is stale even if the owner returned activity.
    """

    projection: dict[str, object] | None
    status: ReadStatus | None = None


async def query_activity(
    restore: RestoreActivity,
    activity: SessionReads,
    session_id: str,
    *,
    options: ActivityResolutionOptions = _DEFAULT_ACTIVITY_RESOLUTION_OPTIONS,
) -> ActivityResolution:
    """Resolve one unknown session using cache and revision-safe observation.

    For example, a cached lazy result is returned without starting another Lody
    request, while a missing session raises ``MissingSessionError``.

    Returns
    -------
    ActivityResolution
        The optional projection and outcome of any attempted live read.

    Raises
    ------
    MissingSessionError
        If the identity is absent from the configured workspace.
    """
    previous = await activity.queries.projection(session_id)
    if previous is None:
        raise MissingSessionError
    if previous.get("state") != "unknown":
        if options.include_known:
            return ActivityResolution((await restore([previous]))[0])
        return ActivityResolution(None)

    cached = await restore_cached_activities(restore, [previous])
    if cached[0] is not None:
        return ActivityResolution(cached[0])

    result = await activity.activity_result(session_id, previous)
    observed = result.value
    if observed is None:
        return ActivityResolution(None, result.status)

    projection = apply_observation(previous, observed, 0, options.observed_at_ms())
    for key in (
        "machineId",
        "title",
        "archived",
        "removed",
        "lastEvidenceGeneration",
    ):
        projection[key] = previous.get(key)
    projection["_sourceGeneration"] = result.generation
    projection["activitySource"] = "lazy"
    return ActivityResolution(projection, result.status)


async def resolve_and_remember_activity(
    store: Store,
    activity: SessionReads,
    session_id: str,
    *,
    options: ActivityResolutionOptions = _DEFAULT_ACTIVITY_RESOLUTION_OPTIONS,
) -> ActivityResolution:
    """Apply the sidecar command only to newly observed activity.

    Returns
    -------
    ActivityResolution
        For example, a rejected write reports stale and returns no projection.
    """
    outcome = await query_activity(
        store.restore_activity, activity, session_id, options=options
    )
    if outcome.status != ReadStatus.AVAILABLE or outcome.projection is None:
        return outcome
    remembered = await store.remember_activity(outcome.projection)
    status = ReadStatus.STALE if remembered is None else outcome.status
    return ActivityResolution(remembered, status)


async def restore_cached_activities(
    restore: RestoreActivity, projections: list[dict[str, object]]
) -> list[dict[str, object] | None]:
    """Restore only cache hits while preserving input order for a request batch.

    For example, an unknown session without a retained cache entry maps to
    ``None`` and remains eligible for a fresh observer read.

    Returns
    -------
    list[dict[str, object] or None]
        Lazy projections aligned with the supplied session projections.
    """
    if not projections:
        return []
    restored = await restore(projections)
    return [
        projection if projection.get("activitySource") == "lazy" else None
        for projection in restored
    ]


@dc.dataclass(frozen=True, slots=True)
class ActivityResolver:
    """Share the sidecar command and owner queries across both HTTP resources."""

    store: Store
    activity: SessionReads

    async def resolve(
        self, session_id: str, *, include_known: bool = False
    ) -> ActivityResolution:
        """Resolve a request using the workspace bound at composition.

        Returns
        -------
        ActivityResolution
            For example, a batch member omits already known activity.
        """
        return await resolve_and_remember_activity(
            self.store,
            self.activity,
            session_id,
            options=ActivityResolutionOptions(include_known=include_known),
        )
