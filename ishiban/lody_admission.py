"""Coordinate Lody command starts across the local API and collector processes."""

import asyncio
import collections
import contextlib
import contextvars
import dataclasses as dc
import fcntl
import secrets
import time
import typing as typ

import msgspec

from ishiban.lody_allowance import is_charged
from ishiban.lody_budget import Budget, Lane, opaque
from ishiban.lody_feedback import Feedback, classify
from ishiban.lody_traffic import Traffic, measured
from ishiban.lody_usage import REUSED
from ishiban.protocol import ProtocolError, decode_catalogue

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib


_FILE_LIMIT = 2_097_152

type Measure = cabc.Callable[[Traffic], contextlib.AbstractAsyncContextManager[None]]


class DeferredError(ProtocolError):
    """An unavailable read, never evidence of absence or inactivity.

    ``retry_after`` estimates the seconds until a start could be admitted. It
    is None when no wait helps, for example after a refused sign-in.
    """

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        """Keep the wait beside the fixed message."""
        super().__init__(message)
        self.retry_after = retry_after


def _jitter() -> float:
    """Draw positive-only jitter so no provider floor is shortened.

    Returns
    -------
    float
        Up to one quarter of the current backoff.
    """
    return secrets.randbelow(251) / 1000


@dc.dataclass(frozen=True, slots=True)
class Admission:
    """Own the local file adapter. No lock spans network I/O."""

    directory: pathlib.Path
    interactive: bool = False
    clock: cabc.Callable[[], float] = time.time
    jitter: cabc.Callable[[], float] = _jitter
    reused: collections.Counter[str] = dc.field(default_factory=collections.Counter)
    optional_limit: int | None = None
    measure: Measure = measured

    def _locked[T](
        self, change: cabc.Callable[[Budget], T], *, is_saved: bool = True
    ) -> T:
        """Serialize a bounded state change and atomically publish it.

        Without ``is_saved`` the change is discarded after its result is read.

        Returns
        -------
        T
            For example, a reservation token only after the write succeeds.

        Raises
        ------
        DeferredError
            When the local file exceeds the read bound.
        """
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / "budget.json"
        with (self.directory / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with path.open("rb") as source:
                    data = source.read(_FILE_LIMIT + 1)
                if len(data) > _FILE_LIMIT:
                    message = "Admission state exceeds its bound."
                    raise DeferredError(message)
                state = msgspec.json.decode(data, type=Budget)
            except FileNotFoundError:
                state = Budget()
            before = msgspec.json.encode(state)
            value = change(state)
            encoded = msgspec.json.encode(state)
            if is_saved and before != encoded:
                temporary = path.with_suffix(".pending")
                temporary.write_bytes(encoded)
                temporary.replace(path)
            return value

    async def apply[T](self, change: cabc.Callable[[Budget], T]) -> T:
        """Run a file transaction outside the event loop.

        Returns
        -------
        T
            The result of the transition.

        Raises
        ------
        DeferredError
            When a safe shared decision cannot be made.
        """
        reused = collections.Counter(self.reused)
        self.reused.clear()
        try:
            return await self._transact(reused, change, is_saved=True)
        except DeferredError:
            self.reused.update(reused)
            raise

    async def inspect[T](self, view: cabc.Callable[[Budget], T]) -> T:
        """Read the shared state without writing it.

        Cache hits that this process still holds appear in the view. They stay
        pending for the next ``apply``.

        Returns
        -------
        T
            For example, a report for an operator.
        """
        return await self._transact(
            collections.Counter(self.reused), view, is_saved=False
        )

    async def _transact[T](
        self,
        reused: collections.Counter[str],
        change: cabc.Callable[[Budget], T],
        *,
        is_saved: bool,
    ) -> T:
        """Add cache hits to the state, then run one step outside the loop.

        Returns
        -------
        T
            The result of the step.

        Raises
        ------
        DeferredError
            When the shared file cannot be read or written.
        """

        def counted(state: Budget) -> T:
            """Record earlier cache hits with this change.

            Returns
            -------
            T
                The result of the transition.
            """
            for name, hits in reused.items():
                state.usage.count(name, "reused", self.clock(), hits)
            return change(state)

        try:
            return await asyncio.to_thread(
                lambda: self._locked(counted, is_saved=is_saved)
            )
        except OSError, msgspec.DecodeError:
            message = "Lody admission state unavailable."
            raise DeferredError(message) from None

    async def offline_slot(self) -> None:
        """Prevent a reconnect loop from repeatedly launching local scans.

        Raises
        ------
        DeferredError
            When another worker recently claimed the cache read.
        """

        def claim(state: Budget) -> float:
            """Claim one five-minute interval across healthy generations.

            Returns
            -------
            float
                Zero for the first process, or the seconds that others wait.
            """
            now = self.clock()
            if state.offline_after > now:
                return state.offline_after - now
            state.offline_after = now + 300
            return 0

        if wait := await self.apply(claim):
            message = "Offline catalogue recently checked."
            raise DeferredError(message, wait)

    async def wait_for_attachment(self) -> None:
        """Keep startup discovery from forcing a spurious observer failure."""
        deadline = await self.apply(
            lambda state: max(
                state.next_start, state.lease, state.cooldown, state.optional_after
            )
        )
        delay = deadline - self.clock()
        if delay > 0:
            await asyncio.sleep(min(300, delay))

    async def start(self, lane: Lane) -> int:
        """Prefer interactive work by reserving a quiet window after demand.

        Returns
        -------
        int
            A durable single-flight token.

        Raises
        ------
        DeferredError
            If the provider or lane has no available slot.
        """

        def claim(state: Budget) -> tuple[int, float | None, bool]:
            """Record demand before checking shared capacity.

            Returns
            -------
            tuple[int, float or None, bool]
                The reservation token, or zero with the wait for a slot and
                whether only the optional allowance caused it.
            """
            now = self.clock()
            if self.optional_limit is not None:
                state.allowance.limit = self.optional_limit
            if self.interactive:
                state.optional_after = max(state.optional_after, now + 30)
            # Otherwise a clock that moved back would overstate the wait.
            state.allowance.settle(now)
            ready = state.ready_at(lane, interactive=self.interactive)
            wait = None if ready is None else max(0.0, ready - now)
            token = state.reserve(lane, now, interactive=self.interactive)
            return token, wait, state.is_out_of_allowance(lane, now)

        token, wait, is_spent = await self.apply(claim)
        if not token:
            if is_spent and (on_spent := ON_SPENT.get()) is not None:
                on_spent()
            message = "Lody read deferred by the shared workspace budget."
            raise DeferredError(message, wait)
        return token

    async def room(self, session: str, delay: int) -> None:
        """Avoid all optional work briefly and fence the affected room longer."""

        def record(state: Budget) -> None:
            """Keep room-specific refusals separate from workspace strikes."""
            now = self.clock()
            state.rooms += 1
            state.optional_after = max(state.optional_after, now + 300)
            state.defer(opaque(session), now, max(300, delay), self.jitter())
            state.successes = 0

        await self.apply(record)

    async def read(
        self,
        lane: Lane,
        operation: cabc.Callable[[], cabc.Awaitable[bytes]],
        *,
        validate_success: cabc.Callable[[bytes], object] | None = None,
    ) -> bytes:
        """Account for errors, timeouts and cancellation at the shared boundary.

        Returns
        -------
        bytes
            The original bounded value for the owning decoder.
        """
        token = await self.start(lane)
        result = Feedback()
        fingerprint, traffic = "", Traffic()
        # Only charged work needs its real cost.
        is_measured = is_charged(lane.name, interactive=self.interactive)
        watch = self.measure(traffic) if is_measured else contextlib.nullcontext()
        try:
            async with watch:
                raw = await operation()
            outcome = classify(raw, self.clock())
            # Refusals lack a success payload and must keep their retry hint.
            if outcome.kind == "success":
                if validate_success is not None:
                    validate_success(raw)
                if lane.name == "session.list":
                    outcome, fingerprint = _catalogue_outcome(raw, outcome)
            result = outcome
            return raw
        finally:

            def finish(state: Budget) -> None:
                """Record the outcome before returning the response."""
                if fingerprint and token == state.sequence:
                    state.catalogue = fingerprint
                    state.offline_after = self.clock() + 300
                now = self.clock()
                state.allowance.correct(token, traffic.received, now)
                state.finish(lane, token, result, (now, self.jitter()))

            await self.apply(finish)


def _catalogue_outcome(raw: bytes, outcome: Feedback) -> tuple[Feedback, str]:
    """Restrict freshness evidence to complete, validated catalogues.

    Returns
    -------
    tuple[Feedback, str]
        A partial list, for example, earns neither success nor a fingerprint.
    """
    page = decode_catalogue(raw)
    if not page.complete:
        return Feedback(), ""
    return outcome, catalogue_key(page)


def catalogue_key(page: object) -> str:
    """Fingerprint validated facts, ignoring transport formatting.

    Returns
    -------
    str
        Identical evidence yields the same local key.
    """
    return opaque(msgspec.json.encode(page).decode())


# A quiet-session poll binds this to keep its place when the allowance is spent.
ON_SPENT = contextvars.ContextVar["cabc.Callable[[], None] | None"](
    "lody_allowance_spent", default=None
)
ACTIVE = contextvars.ContextVar[Admission | None]("lody_admission", default=None)


@contextlib.contextmanager
def shared_budget(
    directory: pathlib.Path,
    workspace: str,
    *,
    interactive: bool = False,
    optional_limit: int | None = None,
) -> cabc.Iterator[None]:
    """Bind one user and selector across CLI processes and child tasks.

    ``optional_limit`` replaces the stored hourly allowance in kilobytes with
    this process's next request to start. None keeps the stored value.

    Yields
    ------
    None
        For example, the API and collector share the same durable deadlines.
    """
    admission = Admission(
        directory.parent / "ishiban-lody-admission" / opaque(workspace),
        interactive,
        optional_limit=optional_limit,
    )
    with ACTIVE.set(admission), REUSED.set(admission.reused):
        yield


async def observe_feedback(line: bytes) -> None:
    """Charge a workspace diagnostic without disconnecting an active observer."""
    admission = ACTIVE.get()
    if admission is None:
        return
    result = classify(line, admission.clock())
    match result.kind:
        case "limited":
            await admission.apply(
                lambda state: state.refusal(
                    admission.clock(), result.minimum, admission.jitter()
                )
            )
        case "auth":
            await admission.apply(lambda state: setattr(state, "disabled", True))
