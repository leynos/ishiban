"""Decide refusal polling and classify refresh outcomes for one source.

The source refresh runner supplies monotonic timestamps and owns all waiting,
admission and reporting. A cancelled wait never advances the schedule.
"""

import dataclasses as dc
import typing as typ

type RefreshEvent = typ.Literal[
    "early_poll", "deadline_expired", "provider_failure", "identity_conflict"
]
type RefreshOutcome = typ.Literal["deferred", "timeout", "unavailable", "disabled"]


def refresh_outcome(event: RefreshEvent) -> RefreshOutcome:
    """Distinguish the refresh deadline from failures inside the provider.

    Returns
    -------
    RefreshOutcome
        For example, a provider's own timeout is a provider failure and
        counts as unavailable. Only expiry of the shared budget counts as
        a refresh timeout.
    """
    match event:
        case "early_poll":
            return "deferred"
        case "deadline_expired":
            return "timeout"
        case "provider_failure":
            return "unavailable"
        case "identity_conflict":
            return "disabled"


@dc.dataclass(frozen=True, slots=True)
class RefreshSchedule:
    """Preserve one worker's next refusal poll across observer generations."""

    next_refusal_poll: float | None = None

    def delay(self, now: float, *, blocked: bool) -> float:
        """Decide how long a refused poll must wait before seeking admission.

        Returns
        -------
        float
            For example, a deadline of 300 at time 60 defers a refused
            worker by 240 seconds. A healthy worker never waits here.
        """
        if not blocked or self.next_refusal_poll is None:
            return 0.0
        return max(0.0, self.next_refusal_poll - now)

    def admitted(
        self, now: float, interval: float, *, blocked: bool
    ) -> RefreshSchedule:
        """Schedule the next refusal poll from the actual admission time.

        Returns
        -------
        RefreshSchedule
            For example, a healthy refresh leaves an earlier refusal
            deadline intact in case the next attachment is also refused.
        """
        if not blocked:
            return self
        return RefreshSchedule(now + interval)
