"""Run bounded native status probes and aggregate fixed failure categories.

``LiveBackgroundSweeper`` supplies catalogue revision and guarded publication.
``ishiban.native_status_reader`` supplies typed status or failure evidence.
The batch reaps probe tasks before reporting one count per failed category, and
it owns the only per-sweep failure warning so a direct read never logs.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.native_status_reader import NativeStatusOutcome
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban.domain import CatalogueEntry
    from ishiban.live_background_probe import LiveBackgroundSweeper

LOGGER = diagnostics.get_logger("ishiban.live_background_probe")
LIVE_STATUS_CONCURRENCY = 4
FAILURE_CATEGORIES = ("deadline", "protocol", "cli", "unavailable")

type StatusReader = cabc.Callable[
    [str, str, str], cabc.Awaitable[NativeStatusOutcome | bool | None]
]


@dc.dataclass(frozen=True, slots=True)
class NativePublication:
    """A status decision bound to the catalogue revision it observed."""

    session_id: str
    expected_revision: int
    is_active: bool


def _status_outcome(*, value: NativeStatusOutcome | bool | None) -> NativeStatusOutcome:
    """Adapt injected legacy readers to the typed batch outcome contract.

    Returns
    -------
    NativeStatusOutcome
        Verified membership or unavailable injected evidence.
    """
    if isinstance(value, NativeStatusOutcome):
        return value
    if value is None:
        return NativeStatusOutcome(failure_category="unavailable")
    return NativeStatusOutcome(status=value)


@dc.dataclass(slots=True)
class NativeSweepBatch:
    """Own one sweep's bounded child tasks and aggregate failure count."""

    sweeper: LiveBackgroundSweeper
    persist_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]]
    read_status: StatusReader
    revision: int
    semaphore: asyncio.Semaphore = dc.field(init=False)
    updated: int = 0
    failure_counts: dict[str, int] = dc.field(default_factory=dict)

    def __post_init__(self) -> None:
        """Share the collector-wide Lody budget with other reader families."""
        self.semaphore = self.sweeper.semaphore

    async def run(self, candidates: list[str]) -> int:
        """Probe and reap every selected child before reporting one outcome.

        Returns
        -------
        int
            Persisted native membership changes in this bounded sweep.
        """
        # Queue only active workers. A full page of semaphore waiters can
        # consume the entire lifetime of a later metadata or activity read.
        try:
            await run_bounded_workers(
                candidates, self._probe_one, concurrency=LIVE_STATUS_CONCURRENCY
            )
        finally:
            self.report_failures()
        return self.updated

    def report_failures(self) -> None:
        """Emit one fixed aggregate warning per category present in the sweep."""
        for category in FAILURE_CATEGORIES:
            count = self.failure_counts.get(category, 0)
            if count:
                LOGGER.warning(
                    "Native background sweep probes unavailable "
                    f"category={category} count={count}"
                )

    def record_failure(self, category: str) -> None:
        """Count one fixed failure label without retaining session identity."""
        self.failure_counts[category] = self.failure_counts.get(category, 0) + 1

    async def _probe_one(self, session_id: str) -> None:
        """Probe under the shared semaphore and persist only current results."""
        async with self.semaphore:
            outcome = _status_outcome(
                value=await self.read_status(
                    self.sweeper.workspace, session_id, self.sweeper.executable
                )
            )
        if outcome.failure_category is not None:
            self.record_failure(outcome.failure_category)
            return
        status = outcome.status
        if status is None:
            return
        if await self.sweeper.publish_native_status(
            NativePublication(session_id, self.revision, status),
            self.persist_entry,
        ):
            self.updated += 1
