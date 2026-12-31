"""Finish one dispatch snapshot across separately admitted Lody reads.

The shared Lody budget permits one start at a time, so five catalogue reads
cannot all begin together. ``CatalogueRefresh`` keeps each validated part while
the others wait for a slot. ``StudioLodyReader`` owns the only instance. Reuse
it for a Lody read that needs several commands before it can publish anything.
"""

import asyncio
import dataclasses as dc
import datetime as dt
import math
import typing as typ

import msgspec

from ishiban.lody_admission import DeferredError
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage.remote_cache_clock import CacheClock

    type Source = cabc.Callable[[], cabc.Awaitable[tuple[object, ...]]]

CATALOGUE_TTL_SECONDS = 600
LISTED_FAILURES = (OSError, TimeoutError, ProtocolError, msgspec.DecodeError)
# A lease lasts up to 90 seconds and recovery spacing 60. A longer wait is a
# provider cooldown, which the next request resumes from instead.
MAX_PARK_SECONDS = 120.0
# Another read can finish long before its lease ends, so look again sooner.
RECHECK_SECONDS = 10.0
MAX_REFRESH_WAIT_SECONDS = 600.0


@dc.dataclass(frozen=True, slots=True)
class CataloguePart:
    """One validated component and the period for which it may be published."""

    rows: tuple[object, ...]
    fetched_at: str
    expires_at: str


@dc.dataclass(frozen=True, slots=True)
class RefreshProgress:
    """Describe an unfinished refresh without naming any workspace resource."""

    completed: int
    total: int
    retry_after_seconds: int

    def payload(self) -> dict[str, int]:
        """Render the fields shared by the HTTP and MCP responses.

        Returns
        -------
        dict[str, int]
            For example, two of five components with a ten-second wait.
        """
        return {
            "completed": self.completed,
            "total": self.total,
            "retryAfterSeconds": self.retry_after_seconds,
        }


def _soonest(errors: list[DeferredError]) -> DeferredError:
    """Choose the deferral that ends first.

    Returns
    -------
    DeferredError
        One without a retry time only when no other has one.
    """
    return min(
        errors,
        key=lambda error: math.inf if error.retry_after is None else error.retry_after,
    )


@dc.dataclass(frozen=True, slots=True)
class _Attempt:
    """Bind one collection to its clock, its sources and what has failed."""

    clock: CacheClock
    sources: cabc.Mapping[str, Source]
    failures: dict[str, Exception] = dc.field(default_factory=dict)

    def due(self, parts: cabc.Container[str]) -> list[str]:
        """List the sources that still need a read.

        Returns
        -------
        list[str]
            Sources without a current part, except those that already failed.
        """
        return [
            name
            for name in self.sources
            if name not in parts and name not in self.failures
        ]


class CatalogueRefresh:
    """Retain validated parts until every source has a current one.

    ``parked`` is set while the refresh waits for a slot, so that a request can
    return the last good snapshot instead of waiting for the whole schedule.
    The caller must run at most one ``collect`` at a time.
    """

    def __init__(
        self, *, sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep
    ) -> None:
        """Start without parts. ``sleep`` lets a test move time instead."""
        self.parked = asyncio.Event()
        self._sleep = sleep
        self._workspace_id = ""
        self._parts: dict[str, CataloguePart] = {}
        self._total = 0
        self._retry_at: dt.datetime | None = None

    @property
    def is_unfinished(self) -> bool:
        """Whether an admission deferral, not a failure, holds the refresh up."""
        return self._retry_at is not None

    def progress(self, clock: CacheClock) -> RefreshProgress | None:
        """Report a deferred refresh, or None when nothing is waiting.

        Returns
        -------
        RefreshProgress or None
            At least one second to wait, so a client cannot poll in a loop.
        """
        if self._retry_at is None:
            return None
        delay = math.ceil((self._retry_at - clock.read()).total_seconds())
        return RefreshProgress(len(self._parts), self._total, max(1, delay))

    async def collect(
        self,
        workspace_id: str,
        clock: CacheClock,
        sources: cabc.Mapping[str, Source],
    ) -> dict[str, CataloguePart]:
        """Read each missing or expired source once, waiting for slots.

        One failure does not stop the other sources. Their parts stay for the
        next call, which reads only what is still missing.

        Returns
        -------
        dict[str, CataloguePart]
            One current part for every source.

        Raises
        ------
        DeferredError
            If the next slot is too far away to wait for.
        """
        if workspace_id != self._workspace_id:
            self._parts.clear()
            self._workspace_id = workspace_id
        self._total = len(sources)
        attempt = _Attempt(clock, sources)
        try:
            await self._fill(attempt)
        except DeferredError:
            # A provider failure explains the pause better than the pause does.
            if not attempt.failures:
                raise
        finally:
            self.parked.clear()
        self._retry_at = None
        if attempt.failures:
            failure = next(iter(attempt.failures.values()))
            raise failure
        return dict(self._parts)

    def finish(self) -> None:
        """Forget the parts and their count once their snapshot is stored."""
        self._parts.clear()
        self._total = 0

    async def _fill(self, attempt: _Attempt) -> None:
        """Alternate between offered starts and waits until nothing is due."""
        waited = 0.0
        while due := attempt.due(self._current(attempt.clock)):
            deferrals = await self._read_due(attempt, due)
            if deferrals:
                waited += await self._park(attempt.clock, _soonest(deferrals), waited)

    def _current(self, clock: CacheClock) -> dict[str, CataloguePart]:
        """Forget expired parts, so a snapshot never mixes in an obsolete one.

        Returns
        -------
        dict[str, CataloguePart]
            Parts that may still be published.
        """
        now = clock.now_iso()
        self._parts = {
            name: part for name, part in self._parts.items() if now < part.expires_at
        }
        return self._parts

    async def _read_due(self, attempt: _Attempt, due: list[str]) -> list[DeferredError]:
        """Offer every due source one start, keeping whatever succeeds.

        Returns
        -------
        list[DeferredError]
            Refused starts. Each has run no command.
        """
        deferrals: list[DeferredError] = []
        self.parked.clear()
        for name in due:
            fetched_at = attempt.clock.now_iso()
            expires_at = attempt.clock.after_iso(CATALOGUE_TTL_SECONDS)
            try:
                rows = await attempt.sources[name]()
            except DeferredError as error:
                deferrals.append(error)
            except LISTED_FAILURES as error:
                attempt.failures[name] = error
            else:
                self._parts[name] = CataloguePart(rows, fetched_at, expires_at)
        return deferrals

    async def _park(
        self, clock: CacheClock, error: DeferredError, waited: float
    ) -> float:
        """Let requests go, then wait for the next possible slot.

        Returns
        -------
        float
            Seconds waited. The deferral itself is raised again without a retry
            time, or beyond either waiting limit.
        """
        if error.retry_after is None:
            self._retry_at = None
            raise error
        self._retry_at = clock.read() + dt.timedelta(seconds=error.retry_after)
        is_too_far = error.retry_after > MAX_PARK_SECONDS
        if is_too_far or waited >= MAX_REFRESH_WAIT_SECONDS:
            raise error
        delay = min(error.retry_after, RECHECK_SECONDS)
        self.parked.set()
        await self._sleep(delay)
        return delay
