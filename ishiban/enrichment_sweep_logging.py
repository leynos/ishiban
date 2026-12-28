"""Report collector enrichment sweeps and individual quiet polls.

``ishiban.enrichment_sweep.EnrichmentSweepExecutor`` records the selected page
sizes and committed quiet-write counts after each sweep, then calls
``SweepSummary.log`` once. The summary uses the existing
``ishiban.activity_enrichment`` diagnostic logger and the fixed field set
documented by ADR 0015.

This module owns formatting and emission only. It retains no session or
workspace identities, performs no writes and takes no part in scheduling.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    from ishiban.quiet_polls import PollReport

POLL_LOGGER = diagnostics.get_logger("ishiban.quiet_polls")
LOGGER = diagnostics.get_logger("ishiban.activity_enrichment")


@dc.dataclass(frozen=True, slots=True)
class SweepSummary:
    """Fixed aggregate counts and duration for one enrichment sweep."""

    unknown_candidates: int
    recency_candidates: int
    activity_committed: int
    recency_committed: int
    elapsed_ms: int
    refused: int = 0

    def log(self) -> None:
        """Emit one identity-free aggregate record for this sweep."""
        refusal = (
            f" category=foreign_owner foreign_owner_count={self.refused}"
            if self.refused
            else ""
        )
        LOGGER.info(
            f"operation=collector_enrichment "
            f"unknown_candidates={self.unknown_candidates} "
            f"recency_candidates={self.recency_candidates} "
            f"activity_committed={self.activity_committed} "
            f"recency_committed={self.recency_committed} "
            f"elapsed_ms={self.elapsed_ms}{refusal}"
        )


def report_poll(report: PollReport) -> None:
    """Emit a bounded poll record, for example a declined activity read."""
    POLL_LOGGER.info(
        f"operation=quiet_poll kind={report.kind} "
        f"outcome={report.outcome or 'declined'} "
        f"sessions={report.sessions} "
        f"elapsed_ms={max(0, int(report.elapsed_seconds * 1000))} "
        f"wait_seconds={int(report.wait_seconds)}"
    )


def report_retry() -> None:
    """Report storage outages without a session ID or raw exception."""
    POLL_LOGGER.warning("Quiet session poll storage unavailable; retrying.")
