"""Query stored evidence, observe an owner and save fresh activity separately.

ActivityResolver.prepare_batch applies the same eligibility rule as a single
query. Only pending members need a live observation. The sidecar adapter owns
projection markers, database exceptions and storage formats.
"""

import dataclasses as dc
import time
import typing as typ

from ishiban.domain import (
    SessionProjection,
    StorageUnavailableError,
    needs_activity,
    retain_activity,
)
from ishiban.session_read_results import ReadStatus

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ObservedSession
    from ishiban.session_read_results import ReadResult


type Lookup[View] = cabc.Callable[[str], cabc.Awaitable[View | None]]
type RestoreActivity[View] = cabc.Callable[
    [list[View]], cabc.Awaitable[list[StoredActivity[View]]]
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
class ActivityResolution[View]:
    """Keep the live outcome until the HTTP adapter selects its response.

    A known or cached projection needs no owner read, so its status is absent.
    A rejected sidecar write is stale even if the owner returned activity.
    """

    projection: View | None
    status: ReadStatus | None = None
    pending: View | None = None


@dc.dataclass(frozen=True, slots=True)
class StoredActivity[View]:
    """Keep a restored view together with the adapter's cache verdict."""

    projection: View
    cached: bool


@dc.dataclass(slots=True)
class ActivityBatch[View]:
    """Partition one bounded request before starting live observations."""

    cached: list[tuple[str, View]] = dc.field(default_factory=list)
    immediate: list[str] = dc.field(default_factory=list)
    pending: list[str] = dc.field(default_factory=list)
    failed: dict[str, StorageUnavailableError] = dc.field(default_factory=dict)


async def query_activity[View](
    projection: cabc.Awaitable[View | None],
    facts: cabc.Callable[[View], SessionProjection],
    restore: RestoreActivity[View],
    *,
    options: ActivityResolutionOptions = _DEFAULT_ACTIVITY_RESOLUTION_OPTIONS,
) -> ActivityResolution[View]:
    """Consult the journal and sidecar without contacting a provider.

    Propagates ``StorageUnavailableError`` if the projection lookup or sidecar
    restore fails. Neither failure initiates a provider read or write.

    Returns
    -------
    ActivityResolution
        For example, a cache miss carries the pending projection for observation.

    Raises
    ------
    MissingSessionError
        If the identity is absent from the configured workspace.
    """
    previous = await projection
    if previous is None:
        raise MissingSessionError
    unknown = needs_activity(facts(previous).state)
    if not unknown and not options.include_known:
        return ActivityResolution(None)
    (stored,) = await restore([previous])
    if unknown and not stored.cached:
        return ActivityResolution(None, pending=previous)
    return ActivityResolution(stored.projection)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ActivityUpdate:
    """Carry retained facts and fresh turn evidence to the projection adapter."""

    facts: SessionProjection
    observed: ObservedSession
    generation: int | None
    observed_at: int


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ActivityResolver[View]:
    """Bind stored queries, live observation and the sidecar command separately."""

    workspace_id: str
    projection: Lookup[View]
    facts: cabc.Callable[[View], SessionProjection]
    restore: RestoreActivity[View]
    observe: cabc.Callable[
        [str, SessionProjection], cabc.Awaitable[ReadResult[ObservedSession]]
    ]
    project: cabc.Callable[[View, ActivityUpdate], View]
    remember: cabc.Callable[[View], cabc.Awaitable[View | None]]

    async def query(
        self,
        session_id: str,
        *,
        options: ActivityResolutionOptions = _DEFAULT_ACTIVITY_RESOLUTION_OPTIONS,
    ) -> ActivityResolution[View]:
        """Read local evidence only.

        Propagates ``StorageUnavailableError`` if the projection lookup or
        sidecar restore fails.

        Returns
        -------
        ActivityResolution
            For example, an unknown cache miss needs a separate observation.
        """
        return await query_activity(
            self.projection(session_id), self.facts, self.restore, options=options
        )

    async def observe_activity(
        self,
        session_id: str,
        previous: View,
        *,
        options: ActivityResolutionOptions = _DEFAULT_ACTIVITY_RESOLUTION_OPTIONS,
    ) -> ActivityResolution[View]:
        """Ask the recorded provider for live evidence without saving it.

        Returns
        -------
        ActivityResolution
            For example, a timeout returns an unavailable outcome.
        """
        facts = self.facts(previous)
        result = await self.observe(session_id, facts)
        if result.value is None:
            return ActivityResolution(None, result.status)
        update = ActivityUpdate(
            facts=retain_activity(facts, result.value),
            observed=result.value,
            generation=result.generation,
            observed_at=options.observed_at_ms(),
        )
        return ActivityResolution(self.project(previous, update), result.status)

    async def resolve_and_remember_activity(
        self,
        session_id: str,
        *,
        options: ActivityResolutionOptions = _DEFAULT_ACTIVITY_RESOLUTION_OPTIONS,
    ) -> ActivityResolution[View]:
        """Read stored evidence, observe a pending owner and save fresh results.

        Propagates ``StorageUnavailableError`` on a failed projection lookup,
        sidecar restore or sidecar save.

        Returns
        -------
        ActivityResolution
            For example, a rejected write reports stale and returns no projection.
        """
        stored = await self.query(session_id, options=options)
        if stored.pending is None:
            return stored
        outcome = await self.observe_activity(
            session_id, stored.pending, options=options
        )
        return await self.persist_activity(outcome)

    async def persist_activity(
        self, outcome: ActivityResolution[View]
    ) -> ActivityResolution[View]:
        """Offer only a successful observation to the guarded sidecar writer.

        Propagates ``StorageUnavailableError`` if the sidecar save fails.

        Returns
        -------
        ActivityResolution
            For example, cached evidence has no live status and skips the write.
        """
        if outcome.status != ReadStatus.AVAILABLE or outcome.projection is None:
            return outcome
        remembered = await self.remember(outcome.projection)
        status = ReadStatus.STALE if remembered is None else outcome.status
        return ActivityResolution(remembered, status)

    async def prepare_batch(self, session_ids: list[str]) -> ActivityBatch[View]:
        """Separate cached, immediate, pending and failed members in request order.

        Returns
        -------
        ActivityBatch
            For example, an unavailable projection gets a null frame while a
            cached sibling remains available. No provider runs during preparation.
        """
        batch = ActivityBatch[View]()
        candidates = {}
        for session_id in session_ids:
            try:
                previous = await self.projection(session_id)
            except StorageUnavailableError as error:
                batch.failed[session_id] = error
                continue
            if previous is None or not needs_activity(self.facts(previous).state):
                batch.immediate.append(session_id)
            else:
                candidates[session_id] = previous
        if candidates:
            await self._partition_cache(candidates, batch)
        return batch

    async def _partition_cache(
        self, candidates: dict[str, View], batch: ActivityBatch[View]
    ) -> None:
        """Restore candidates together and retain the original membership order.

        For example, a failed bulk read affects only the candidate subset.
        """
        try:
            stored = await self.restore(list(candidates.values()))
        except StorageUnavailableError as error:
            batch.failed.update(dict.fromkeys(candidates, error))
            return
        for session_id, view in zip(candidates, stored, strict=True):
            if view.cached:
                batch.cached.append((session_id, view.projection))
            else:
                batch.pending.append(session_id)
