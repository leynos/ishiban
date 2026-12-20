"""Apply live evidence to cached projections without advancing the journal.

resolve_and_remember_activity uses SessionReads for the recorded owner and raises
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


async def resolve_and_remember_activity(
    store: Store,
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
    previous = await store.session_projection(session_id)
    if previous is None:
        raise MissingSessionError
    if previous.get("state") != "unknown":
        if options.include_known:
            return ActivityResolution((await store.restore_activity([previous]))[0])
        return ActivityResolution(None)

    cached = await restore_cached_activities(store, [previous])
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
    remembered = await store.remember_activity(projection)
    status = ReadStatus.STALE if remembered is None else result.status
    return ActivityResolution(remembered, status)


async def restore_cached_activities(
    store: Store, projections: list[dict[str, object]]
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
    restored = await store.restore_activity(projections)
    return [
        projection if projection.get("activitySource") == "lazy" else None
        for projection in restored
    ]
