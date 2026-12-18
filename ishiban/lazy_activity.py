"""Read current persisted activity from Lody only when a caller needs it."""

import asyncio
import dataclasses as dc
import time
import typing as typ

import msgspec

from ishiban import domain
from ishiban.cached_lody_reads import CachedLodyReads, CachedReadPolicy
from ishiban.lody import ReadLimits, read_json_object
from ishiban.protocol import SESSION_STATES, TURN_STATES
from ishiban.stale_active_read import (
    IneligibleRead,
    ObservedRead,
    ReadOutcome,
    UnavailableRead,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_OBSERVE_BYTES = 1_048_576
MAX_CACHE_ENTRIES = 256
SUCCESS_CACHE_SECONDS = 300.0
FAILURE_CACHE_SECONDS = 30.0
MAX_CONCURRENT_OBSERVERS = 4
MAX_IN_FLIGHT_OBSERVATIONS = 64
MAX_OBSERVATION_LIFETIME_SECONDS = 45.0
DEFAULT_TIMEOUT_SECONDS = 20.0

type _SessionKey = tuple[str, int] | tuple[str, int, int]


def _monotonic_time() -> float:
    """Return monotonic seconds for cache expiry without using wall-clock time.

    Returns
    -------
    float
        Monotonic seconds suitable for measuring elapsed time.
    """
    return time.monotonic()


type ObserveRunner = cabc.Callable[[cabc.Sequence[str]], cabc.Awaitable[bytes]]
type MonotonicClock = cabc.Callable[[], float]


@dc.dataclass(frozen=True, slots=True)
class LazyActivityOptions:
    """Configure time limits, policy, clock, process runner and child budget.

    The clock drives cache expiry and the runner performs the bounded CLI
    observation. Both default to the process-wide implementations, so injection
    is only needed for deterministic tests of the expiry and failure paths.
    The optional semaphore budgets Lody observations alongside other sweeps.
    """

    timeout: float = DEFAULT_TIMEOUT_SECONDS
    allow_unknown_persisted: bool = False
    clock: MonotonicClock | None = None
    observe_runner: ObserveRunner | None = None
    semaphore: asyncio.Semaphore | None = None


class _ObserveResponse(msgspec.Struct, rename="camel", forbid_unknown_fields=True):
    """Decode the singular response returned by ``lody session observe``."""

    ok: bool
    version: int
    workspace_id: str
    session: msgspec.Raw


def _is_persisted_activity(
    session: domain.ObservedSession,
    session_id: str,
    *,
    allow_unknown: bool = False,
) -> bool:
    """Accept only matching, persisted activity with known protocol vocabularies.

    For example, an ``unknown`` state or metadata-only projection is not
    evidence that a session is active, though stale-active reconciliation may
    opt into persisted ``unknown`` observations to clear stale running turns.

    Returns
    -------
    bool
        Whether the observation is persisted activity for the requested session.
    """
    if session.session_id != session_id or session.source != "persisted":
        return False
    if session.state not in SESSION_STATES:
        return False
    if not allow_unknown and session.state == "unknown":
        return False
    if session.freshness not in {"synced", "unavailable"}:
        return False
    return _has_valid_turns(session)


def _has_valid_turns(session: domain.ObservedSession) -> bool:
    """Validate supplied turns; for example, metadata may omit every turn.

    Returns
    -------
    bool
        Whether every supplied turn has a known state and identity.
    """
    turns = [*session.active_turns]
    if session.latest_turn is not None:
        turns.append(session.latest_turn)
    return all(turn.state in TURN_STATES and bool(turn.user_turn_id) for turn in turns)


@dc.dataclass(eq=False, repr=False)
class LazyActivity:
    """Fetch on-demand session facts with bounded process and cache ownership.

    For example, two reads of the same revision share one Lody subprocess,
    while unrelated reads use at most four subprocesses.
    """

    def __init__(
        self,
        workspace_id: str,
        selector: str,
        executable: str = "lody",
        *,
        options: LazyActivityOptions | None = None,
    ) -> None:
        """Configure one workspace-bound observer service.

        Parameters
        ----------
        workspace_id : str
            Expected workspace identity returned by Lody.
        selector : str
            Workspace selector passed as one CLI argument.
        executable : str, default ``"lody"``
            Lody executable or a test executable path.
        options : LazyActivityOptions or None
            Subprocess time limit, persisted-unknown policy and shared budget.
        """
        resolved_options = options if options is not None else LazyActivityOptions()
        self._workspace_id = workspace_id
        self._selector = selector
        self._executable = executable
        self._timeout = resolved_options.timeout
        self._allow_unknown = resolved_options.allow_unknown_persisted
        self._observe_runner = resolved_options.observe_runner or self._default_runner
        self._semaphore = resolved_options.semaphore or asyncio.Semaphore(
            MAX_CONCURRENT_OBSERVERS
        )
        self._reads = CachedLodyReads[_SessionKey, ReadOutcome](
            CachedReadPolicy(
                capacity=MAX_CACHE_ENTRIES,
                max_inflight=MAX_IN_FLIGHT_OBSERVATIONS,
                success_seconds=SUCCESS_CACHE_SECONDS,
                failure_seconds=FAILURE_CACHE_SECONDS,
            ),
            resolved_options.clock or _monotonic_time,
            self._load,
            is_success=lambda outcome: isinstance(outcome, ObservedRead),
        )

    @classmethod
    def with_unknown_persisted(
        cls,
        workspace_id: str,
        selector: str,
        executable: str = "lody",
        *,
        semaphore: asyncio.Semaphore | None = None,
    ) -> LazyActivity:
        """Create a reader that also accepts persisted ``unknown`` observations.

        Returns
        -------
        LazyActivity
            Workspace-bound observer reader suitable for stale-active clearing.
        """
        return cls(
            workspace_id,
            selector,
            executable,
            options=LazyActivityOptions(
                allow_unknown_persisted=True, semaphore=semaphore
            ),
        )

    async def read(
        self,
        session_id: str,
        revision: int,
        *,
        catalogue_revision: int | None = None,
    ) -> domain.ObservedSession | None:
        """Return cached or freshly observed activity for one revision.

        For example, an unavailable CLI response returns ``None`` and is
        briefly cached to prevent repeated retry bursts. Reconciliation can
        include a catalogue revision so a rejected result cannot satisfy a
        later sweep with the same execution watermark.

        This compatibility adapter deliberately collapses ``ineligible`` and
        ``unavailable`` outcomes into ``None`` for ordinary API callers.
        Stale-active callers must use ``read_outcome`` when the rejection
        reason matters for a guarded commit.

        Returns
        -------
        ObservedSession or None
            The persisted observation or an unavailable marker.
        """
        outcome = await self.read_outcome(
            session_id, revision, catalogue_revision=catalogue_revision
        )
        return outcome.observed if isinstance(outcome, ObservedRead) else None

    async def read_outcome(
        self,
        session_id: str,
        revision: int,
        *,
        catalogue_revision: int | None = None,
    ) -> ReadOutcome:
        """Read one typed cached outcome for stale-active reconciliation.

        Returns
        -------
        ReadOutcome
            Verified observation, ineligible payload or unavailable read.
        """
        key: _SessionKey = (session_id, revision)
        if catalogue_revision is not None:
            key = (session_id, revision, catalogue_revision)
        return await self._reads.read(key) or UnavailableRead()

    async def close(self) -> None:
        """Cancel and reap every observer owned by this service.

        For example, Falcon shutdown terminates pending CLI children before
        the application event loop closes.
        """
        await self._reads.close()

    async def _load(self, key: _SessionKey) -> ReadOutcome:
        """Run one bounded observation for the requested execution revision.

        Returns
        -------
        ReadOutcome
            The validated persisted observation or explicit ineligible result.
        """
        return await self._observe(key[0])

    async def _observe(self, session_id: str) -> ReadOutcome:
        """Run one bounded, shell-free Lody observation.

        Returns
        -------
        ReadOutcome
            The validated persisted observation or explicit ineligible result.
        """
        # Opaque session IDs can begin with a dash; keep them after the separator.
        args: tuple[str, ...] = (
            "session",
            "observe",
            "--workspace",
            self._selector,
            "--json",
            "--",
            session_id,
        )
        async with asyncio.timeout(MAX_OBSERVATION_LIFETIME_SECONDS):
            async with self._semaphore:
                return await self._read_response(args, session_id)

    async def _read_response(
        self,
        args: cabc.Sequence[str],
        session_id: str,
    ) -> ReadOutcome:
        """Read a complete root object before the CLI transport necessarily exits.

        Returns
        -------
        ReadOutcome
            The validated persisted observation or explicit ineligible result.

        """
        data = await self._observe_runner(args)
        return self._decode_response(data, session_id)

    async def _default_runner(self, args: cabc.Sequence[str]) -> bytes:
        """Run the bounded CLI observation with this reader's own limits.

        Returns
        -------
        bytes
            The complete JSON object emitted before the child's EOF.
        """
        return await read_json_object(
            args,
            executable=self._executable,
            limits=ReadLimits(MAX_OBSERVE_BYTES, self._timeout),
        )

    def _decode_response(
        self,
        data: bytes,
        session_id: str,
    ) -> ReadOutcome:
        """Decode and check workspace, protocol version, and persisted evidence.

        Returns
        -------
        ReadOutcome
            The validated persisted observation or explicit ineligible result.
        """
        response = msgspec.json.decode(data, type=_ObserveResponse)
        if response.ok is not True:
            return IneligibleRead()
        if response.version != 1:
            return IneligibleRead()
        if response.workspace_id != self._workspace_id:
            return IneligibleRead()
        session = msgspec.json.decode(
            response.session,
            type=domain.ObservedSession,
        )
        if not _is_persisted_activity(
            session, session_id, allow_unknown=self._allow_unknown
        ):
            return IneligibleRead()
        return ObservedRead(session)
