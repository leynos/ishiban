"""Pace one source independently and report bounded catalogue failures.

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
from ishiban.observer_diagnostics import source_failure_category
from ishiban.session_registry import SessionIdentityConflictError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = diagnostics.get_logger(diagnostics.COLLECTOR)
REFRESH_TIMEOUT_SECONDS = 120.0


@dc.dataclass(slots=True)
class RefreshDiagnostics:
    """Keep per-source counters and log only fixed categories and safe tags."""

    instance: str
    tagged: bool = dc.field(default=False, kw_only=True)
    _counts: dict[str, int] = dc.field(
        default_factory=lambda: dict.fromkeys(
            ("timeout", "unavailable", "deferred", "disabled"), 0
        ),
        init=False,
    )
    _reported_deferrals: int = dc.field(default=0, init=False)

    @property
    def log_suffix(self) -> str:
        """Distinguish supervised workers without exposing source identities."""
        if not self.tagged:
            return ""
        return f" provider_tag={diagnostics.identity_tag(self.instance)}"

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

    def note(
        self,
        outcome: typ.Literal["timeout", "unavailable", "deferred", "disabled"],
        error: Exception | None = None,
    ) -> None:
        """Count each outcome once without logging routine refusal polling."""
        self._counts[outcome] = min(self._counts[outcome] + 1, 2_147_483_647)
        if outcome != "deferred":
            tag = diagnostics.identity_tag(self.instance)
            detail = (
                f" error_class={source_failure_category(error)}"
                if error is not None
                else ""
            )
            LOGGER.warning(
                f"operation=source.refresh category={outcome} "
                f"provider_tag={tag}{detail}"
            )

    def report_deferrals(self) -> None:
        """Summarize interrupted waits once when a refresh gains admission."""
        total = self.outcome_counts()["source.refresh.deferred"]
        if total > self._reported_deferrals:
            self._reported_deferrals = total
            tag = diagnostics.identity_tag(self.instance)
            LOGGER.warning(
                f"operation=source.refresh category=deferrals provider_tag={tag} "
                f"total={total}"
            )


@dc.dataclass(slots=True)
class RefreshPolicy:
    """Retain a refusal deadline for one worker across cancelled refreshes."""

    slots: asyncio.Semaphore
    diagnostics: RefreshDiagnostics
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep
    clock: cabc.Callable[[], float] = time.monotonic
    timeout: float = REFRESH_TIMEOUT_SECONDS
    _next_refusal_poll: float = dc.field(default=0.0, init=False)

    async def run(
        self, operation: cabc.Callable[[], cabc.Awaitable[str | None]], *, blocked: bool
    ) -> str | None:
        """Pace refused reads outside the shared refresh budget.

        Returns
        -------
        str or None
            For example, report an expired refresh only after its cooperative
            cancellation has released resources, including any Cuprum reap.
        """
        if blocked:
            remaining = self._next_refusal_poll - self.clock()
            if remaining > 0:
                self.diagnostics.note("deferred")
                await self.sleep(remaining)
        async with self.slots:
            self.diagnostics.report_deferrals()
            if blocked:
                # A reconnect can cancel this poll before it finishes.
                self._next_refusal_poll = self.clock() + CATALOGUE_INTERVAL_SECONDS
            try:
                async with asyncio.timeout(self.timeout):
                    return await self._attempt(operation)
            except TimeoutError:
                self.diagnostics.note("timeout")
                return "Catalogue refresh timed out. Associations may be stale."

    async def _attempt(
        self, operation: cabc.Callable[[], cabc.Awaitable[str | None]]
    ) -> str | None:
        """Keep upstream timeouts separate from the shared refresh deadline.

        Returns
        -------
        str or None
            For example, a provider's own timeout is an unavailable read.
        """
        try:
            return await operation()
        except (OSError, ProtocolError, SessionIdentityConflictError) as error:
            self.diagnostics.note("unavailable", error)
            return "Catalogue refresh unavailable; associations may be stale."
