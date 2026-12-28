"""Probe one session's native status and publish only a current result.

``LiveBackgroundSweeper`` supplies the catalogue revision and the guarded
publication. A primary session is read through ``ishiban.native_status_reader``;
a peer session goes through ``SessionReads`` within the captured provider
generation. A failed read logs one fixed category and no identity.
"""

import dataclasses as dc
import functools
import typing as typ

from ishiban import diagnostics
from ishiban.native_status_reader import NativeStatusOutcome
from ishiban.provider_sweep import provider_sweep
from ishiban.session_reads import ReadResult, ReadStatus

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain, session_reads
    from ishiban.live_background_probe import LiveBackgroundSweeper

LOGGER = diagnostics.get_logger("ishiban.live_background_probe")
LIVE_STATUS_CONCURRENCY = 4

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
    """Adapt injected legacy readers to the typed probe outcome contract.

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
        For example, a stale read leaves membership alone and logs no failure.
    """
    if result.status in {
        ReadStatus.DECLINED,
        ReadStatus.UNSUPPORTED,
        ReadStatus.MISSING,
        ReadStatus.STALE,
    }:
        return NativeStatusOutcome()
    if result.status == ReadStatus.UNAVAILABLE:
        return NativeStatusOutcome(
            failure_category=result.failure_category or "unavailable"
        )
    return _status_outcome(value=result.value)


@dc.dataclass(frozen=True, slots=True)
class NativeProbe:
    """Bind one status read to the catalogue revision current at its start."""

    sweeper: LiveBackgroundSweeper
    persist_entry: NativePublisher
    read_status: StatusReader
    revision: int
    owner_reads: session_reads.SessionReads | None = dc.field(
        default=None, kw_only=True
    )

    async def run(self, session_id: str) -> bool:
        """Read one session and commit a changed membership.

        Returns
        -------
        bool
            True only when the read changed the stored membership.
        """
        routing = self.sweeper.routing
        persist = self.persist_entry
        is_peer = False
        if routing is not None and not await routing.owns_session(session_id):
            is_peer = True
            scope = await provider_sweep(self.owner_reads, session_id)
            if scope is None:
                return False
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
            LOGGER.warning(
                "Native background probe unavailable "
                f"category={outcome.failure_category}"
            )
            return False
        if outcome.status is None:
            return False
        return await self.sweeper.publish_native_status(
            NativePublication(
                session_id, self.revision, outcome.status, is_peer=is_peer, basis=basis
            ),
            persist,
        )

    async def _primary_probe(
        self, session_id: str
    ) -> tuple[domain.ExecutionBasis | None, NativeStatusOutcome]:
        """Bind the primary CLI probe to the projection read before its permit.

        A poll's last check runs as its permit is gained, so nothing else may
        wait between the permit and the process. An execution change during
        the permit wait makes the captured basis stale, and the guarded write
        then refuses the result.

        Returns
        -------
        tuple
            The captured basis and result. For example, only an unbound test
            sweeper can probe without a row and it cannot commit to storage.
        """
        basis = None
        reads = self.owner_reads
        if reads is not None:
            row = await reads.queries.projection(session_id)
            basis = row.basis if row is not None else None
            if basis is None:
                return None, NativeStatusOutcome()
        async with self.sweeper.semaphore:
            value = await self.read_status(
                self.sweeper.workspace, session_id, self.sweeper.executable
            )
        return basis, _status_outcome(value=value)
