"""Run bounded native status probes and aggregate fixed failure categories.

``LiveBackgroundSweeper`` supplies catalogue revision and guarded publication.
Read primary status through ``ishiban.native_status_reader`` and route peer
probes through ``SessionReads`` within the captured provider generation.
Reap probe tasks before reporting one count per failed category.
"""

import dataclasses as dc
import functools
import typing as typ

from ishiban import diagnostics
from ishiban.native_status_reader import NativeStatusOutcome
from ishiban.provider_sweep import provider_sweep
from ishiban.session_reads import ReadResult, ReadStatus
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban import domain, session_reads
    from ishiban.live_background_probe import LiveBackgroundSweeper

LOGGER = diagnostics.get_logger("ishiban.live_background_probe")
LIVE_STATUS_CONCURRENCY = 4
FAILURE_CATEGORIES = ("deadline", "protocol", "cli", "unavailable")

type NativePublisher = cabc.Callable[[domain.NativeUpdate], cabc.Awaitable[object]]
type StatusReader = cabc.Callable[
    [str, str, str], cabc.Awaitable[NativeStatusOutcome | bool | None]
]


@dc.dataclass(frozen=True, slots=True)
class NativePublication:
    """A status decision bound to the catalogue revision it observed."""

    session_id: str
    expected_revision: int
    is_active: bool
    is_peer: bool = False
    basis: domain.ExecutionBasis | None = None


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


def _peer_outcome(result: ReadResult[bool]) -> NativeStatusOutcome:
    """Separate peer ineligibility from operational failures.

    Returns
    -------
    NativeStatusOutcome
        For example, a stale read leaves membership and failure counts alone.
    """
    if result.status in {ReadStatus.UNSUPPORTED, ReadStatus.MISSING, ReadStatus.STALE}:
        return NativeStatusOutcome()
    if result.status == ReadStatus.UNAVAILABLE:
        return NativeStatusOutcome(
            failure_category=result.failure_category or "unavailable"
        )
    return _status_outcome(value=result.value)


@dc.dataclass(slots=True)
class NativeSweepBatch:
    """Own one sweep's bounded child tasks and aggregate failure count."""

    sweeper: LiveBackgroundSweeper
    persist_entry: NativePublisher
    read_status: StatusReader
    revision: int
    owner_reads: session_reads.SessionReads | None = dc.field(
        default=None, kw_only=True
    )
    semaphore: asyncio.Semaphore = dc.field(init=False)
    updated: int = 0
    failure_counts: dict[str, int] = dc.field(default_factory=dict)

    def __post_init__(self) -> None:
        """Share the collector-wide Lody budget with other reader families."""
        self.semaphore = self.sweeper.semaphore
        if self.owner_reads is None:
            self.owner_reads = self.sweeper.owner_reads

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

    async def _primary_probe(
        self, session_id: str
    ) -> tuple[domain.ExecutionBasis | None, NativeStatusOutcome]:
        """Bind the primary CLI probe to the projection under the shared permit.

        Returns
        -------
        tuple
            The captured basis and result. For example, only an unbound test
            sweeper can probe without a row and it cannot commit to storage.
        """
        async with self.semaphore:
            basis = None
            reads = self.owner_reads
            if reads is not None:
                row = await reads.queries.projection(session_id)
                basis = row.basis if row is not None else None
                if basis is None:
                    return None, NativeStatusOutcome()
            value = await self.read_status(
                self.sweeper.workspace, session_id, self.sweeper.executable
            )
            return basis, _status_outcome(value=value)

    async def _probe_one(self, session_id: str) -> None:
        """Probe under the shared semaphore and persist only current results."""
        routing = self.sweeper.routing
        persist = self.persist_entry
        is_peer = False
        if routing is not None and not await routing.owns_session(session_id):
            is_peer = True
            scope = await provider_sweep(self.owner_reads, session_id)
            if scope is None:
                return
            basis = scope.projection.basis
            result = await scope.reads.lookup(
                session_id, scope.projection, lambda ports: ports.background, show=False
            )
            outcome = _peer_outcome(result)
            persist = functools.partial(
                scope.persist_background, publish=routing.publish_native
            )
        else:
            basis, outcome = await self._primary_probe(session_id)
        if outcome.failure_category is not None:
            self.record_failure(outcome.failure_category)
            return
        status = outcome.status
        if status is None:
            return
        if await self.sweeper.publish_native_status(
            NativePublication(
                session_id, self.revision, status, is_peer=is_peer, basis=basis
            ),
            persist,
        ):
            self.updated += 1
