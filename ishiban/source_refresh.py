"""Run catalogue refreshes using the pure schedule in refresh_policy.

A refusal deadline survives reconnects. The shared semaphore covers only
admitted refresh work, including the cleanup of a cancelled catalogue read.
"""

import asyncio
import dataclasses as dc
import time
import typing as typ

from ishiban import diagnostics
from ishiban.collector_retry import CATALOGUE_INTERVAL_SECONDS
from ishiban.observation import ProtocolError
from ishiban.refresh_policy import RefreshOutcome, RefreshSchedule, refresh_outcome
from ishiban.session_registry import SessionIdentityConflictError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.collector_health import ReconciliationOutcome, RefreshResult

LOGGER = diagnostics.get_logger(diagnostics.COLLECTOR)
REFRESH_TIMEOUT_SECONDS = 120.0


@dc.dataclass(slots=True)
class RefreshDiagnostics:
    """Track bounded per-source totals independently of operator reporting."""

    _counts: dict[str, int] = dc.field(
        default_factory=lambda: dict.fromkeys(
            ("timeout", "unavailable", "deferred", "disabled"), 0
        ),
        init=False,
    )

    def outcome_counts(self) -> dict[str, int]:
        """Expose a copy of the worker's bounded, fixed-label refresh counters.

        Returns
        -------
        dict[str, int]
            For example, source.refresh.deferred counts delayed refusal polls.
        """
        return {
            "source.refresh.timeout": self._counts["timeout"],
            "source.refresh.unavailable": self._counts["unavailable"],
            "source.refresh.deferred": self._counts["deferred"],
            "source.refresh.disabled": self._counts["disabled"],
        }

    def note(self, outcome: RefreshOutcome) -> None:
        """Count one event, saturating each label at the signed 32-bit limit."""
        diagnostics.increment_outcome(self._counts, outcome)

    @property
    def deferred_total(self) -> int:
        """The cumulative number of interrupted or delayed polls."""
        return self._counts["deferred"]


@dc.dataclass(frozen=True, slots=True)
class RefreshSink:
    """Render fixed categories and safe source tags only at the logging edge."""

    instance: str
    tagged: bool = dc.field(default=False, kw_only=True)
    logger: diagnostics.LoggerSink = dc.field(default=LOGGER, kw_only=True)

    @property
    def log_suffix(self) -> str:
        """Distinguish supervised workers without exposing source identities."""
        if not self.tagged:
            return ""
        return f" provider_tag={diagnostics.identity_tag(self.instance)}"

    def failure(self, outcome: RefreshOutcome, error: Exception | None) -> None:
        """Report a failed refresh without disclosing the provider payload."""
        tag = diagnostics.identity_tag(self.instance)
        detail = (
            f" error_class={diagnostics.source_failure_category(error)}"
            if error is not None
            else ""
        )
        self.logger.warning(
            f"operation=source.refresh category={outcome} provider_tag={tag}{detail}"
        )

    def deferrals(self, total: int) -> None:
        """Report a resumed poll once for the new total."""
        tag = diagnostics.identity_tag(self.instance)
        self.logger.warning(
            f"operation=source.refresh category=deferrals provider_tag={tag} "
            f"total={total}"
        )


@dc.dataclass(slots=True)
class RefreshReports:
    """Connect per-worker timing events to counters and a logging sink."""

    sink: RefreshSink
    diagnostics: RefreshDiagnostics = dc.field(
        default_factory=RefreshDiagnostics, init=False
    )

    _reported_deferrals: int = dc.field(default=0, init=False)

    def deferred(self) -> None:
        """Count a delayed poll even when its wait is later cancelled."""
        self.diagnostics.note(refresh_outcome("early_poll"))

    def admitted(self) -> None:
        """Summarize delayed polls only on the next admission."""
        total = self.diagnostics.deferred_total
        if total > self._reported_deferrals:
            self.sink.deferrals(total)
            self._reported_deferrals = total

    def failed(self, outcome: RefreshOutcome, error: Exception | None = None) -> None:
        """Record one failed attempt and notify the injected sink."""
        self.diagnostics.note(outcome)
        self.sink.failure(outcome, error)


@dc.dataclass(slots=True)
class RefreshRunner:
    """Retain a refusal deadline for one worker across cancelled refreshes."""

    slots: asyncio.Semaphore
    reports: RefreshReports
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep
    clock: cabc.Callable[[], float] = time.monotonic
    timeout: float = REFRESH_TIMEOUT_SECONDS
    _schedule: RefreshSchedule = dc.field(default_factory=RefreshSchedule, init=False)

    async def run(
        self,
        operation: cabc.Callable[[], cabc.Awaitable[ReconciliationOutcome]],
        *,
        blocked: bool,
    ) -> RefreshResult:
        """Pace refused reads outside the shared refresh budget.

        Returns
        -------
        RefreshResult
            For example, report an expired refresh only after its cooperative
            cancellation has released resources, including any Cuprum reap.
        """
        remaining = self._schedule.delay(self.clock(), blocked=blocked)
        if remaining:
            self.reports.deferred()
            await self.sleep(remaining)
        async with self.slots:
            self.reports.admitted()
            self._schedule = self._schedule.admitted(
                self.clock(), CATALOGUE_INTERVAL_SECONDS, blocked=blocked
            )
            try:
                async with asyncio.timeout(self.timeout):
                    return await self._attempt(operation)
            except TimeoutError:
                self.reports.failed(refresh_outcome("deadline_expired"))
                return "timeout"

    async def _attempt(
        self, operation: cabc.Callable[[], cabc.Awaitable[ReconciliationOutcome]]
    ) -> RefreshResult:
        """Keep upstream timeouts separate from the shared refresh deadline.

        Returns
        -------
        RefreshResult
            For example, a provider's own timeout is an unavailable read.
        """
        try:
            return await operation()
        except (OSError, ProtocolError, SessionIdentityConflictError) as error:
            self.reports.failed(refresh_outcome("provider_failure"), error)
            return "unavailable"
