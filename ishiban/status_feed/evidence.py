"""Pure judgement of whether exported evidence comes from a reporting collector.

A freshly written file proves only that the exporter ran. This module compares
the collector's recorded health and its last journal write with the export
time, so a recent export of old evidence still reads as stale.
"""

import typing as typ

from ishiban.status_feed.model import FeedEvidence
from ishiban.timestamps import parse_aware_timestamp

if typ.TYPE_CHECKING:
    import datetime as dt

    from ishiban.status_feed.model import FeedCollector

# A following collector writes health after each catalogue refresh, every 300
# seconds. Three missed refreshes distinguish a stopped collector from a slow
# refresh without flapping.
DEFAULT_STALE_AFTER_SECONDS = 900

# Only these recorded states mean an observer is attached to Lody.
ATTACHED_STATES = frozenset({"catalogue_ready", "following"})


def assess_evidence(
    collector: FeedCollector,
    last_journal_write_at: str | None,
    exported_at: dt.datetime,
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
) -> FeedEvidence:
    """Classify the exported evidence as current, degraded, stale or unavailable.

    For example, a ``following`` collector that last wrote an hour before the
    export is ``stale``, however recently the file itself was written.

    Returns
    -------
    FeedEvidence
        The status, its reason and the timestamps that support it.
    """
    status, reason = _status(
        collector,
        None
        if last_journal_write_at is None
        else parse_aware_timestamp(last_journal_write_at),
        exported_at,
        stale_after_seconds,
    )
    return FeedEvidence(
        status=status,
        reason=reason,
        last_observation_at=collector.last_received_at,
        last_journal_write_at=last_journal_write_at,
        stale_after_seconds=stale_after_seconds,
    )


def _status(
    collector: FeedCollector,
    last_write: dt.datetime | None,
    exported_at: dt.datetime,
    stale_after_seconds: int,
) -> tuple[str, str]:
    """Select the first failing freshness condition, most severe first.

    Returns
    -------
    tuple[str, str]
        The status label and a sentence a reader can act on.
    """
    if last_write is None:
        return "unavailable", "The collector has not recorded a readable journal write."
    if collector.state not in ATTACHED_STATES:
        return "stale", f"The collector is {collector.state}, not attached to Lody."
    age_seconds = int((exported_at - last_write).total_seconds())
    if age_seconds > stale_after_seconds:
        reason = (
            f"The collector last wrote to the journal {age_seconds} seconds before "
            f"this export; the limit is {stale_after_seconds} seconds."
        )
        return "stale", reason
    if collector.last_error is not None:
        return "degraded", collector.last_error
    return "current", "The collector is attached and writing to the journal."
