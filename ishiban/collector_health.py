"""Report generation health through the collector lifecycle port.

Reconciliation returns typed outcomes. The collector renders them here
before publishing a health write. Initial publication must succeed before
the caller promotes the holder, and a refusal always takes precedence.
"""

import dataclasses as dc
import enum
import functools
import typing as typ

from ishiban import diagnostics, source_health
from ishiban.collector_retry import retry_lifecycle_write
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import observation
    from ishiban.observation_journal import SourceLifecycle

LOGGER = diagnostics.get_logger(diagnostics.COLLECTOR)
ENRICHMENT_WARNING = "GitHub title enrichment unavailable; cached facts may be stale."


class ReconciliationOutcome(enum.Enum):
    """Distinguish an incomplete catalogue from partial GitHub enrichment."""

    COMPLETE = enum.auto()
    CACHED = enum.auto()
    INCOMPLETE = enum.auto()
    ENRICHMENT_FAILED = enum.auto()


type RefreshResult = ReconciliationOutcome | typ.Literal["timeout", "unavailable"]


def catalogue_warning(outcome: RefreshResult) -> str | None:
    """Render a completed poll at the health reporting boundary.

    Returns
    -------
    str or None
        For example, successful publication clears a previous warning.
    """
    match outcome:
        case "timeout":
            return "Catalogue refresh timed out. Associations may be stale."
        case "unavailable":
            return "Catalogue refresh unavailable; associations may be stale."
        case ReconciliationOutcome.INCOMPLETE:
            return "Catalogue incomplete; associations may be stale."
        case ReconciliationOutcome.ENRICHMENT_FAILED:
            return ENRICHMENT_WARNING
        case ReconciliationOutcome.CACHED:
            return "Offline catalogue verified against an earlier online check."
        case ReconciliationOutcome.COMPLETE:
            return None


@dc.dataclass(slots=True)
class SourceHealth:
    """The health a source task reports, owned by one observer generation.

    The holder carries two independently stated facts:

    - ``state``, the lifecycle phase. It starts at ``catalogue_ready`` because
      the source tasks only exist after ``ready``, and ``promote`` moves it to
      ``following`` once initial reconciliation succeeds. A refresh retry
      therefore keeps reporting ``catalogue_ready`` until the catalogue write
      lands.
    - ``blocked``, an optional refusal that outranks the phase. While Lody has
      refused the observer there is no live stream, so every refresh must
      report ``disconnected`` with the refusal instead of the phase.

    Nothing here is inferred from task existence, and no coroutine reaches into
    another's attribute to choose a state: a source task calls :meth:`report`.

    >>> SourceHealth().report()
    HealthReport(state='catalogue_ready', summary=None)
    >>> SourceHealth(blocked="refused").report("stale").state
    'disconnected'
    """

    state: source_health.HealthState = "catalogue_ready"
    blocked: str | None = None

    @classmethod
    def blocked_by(cls, refusal: str) -> SourceHealth:
        """Return the health of a generation whose observer Lody refused.

        Returns
        -------
        SourceHealth
            A holder that reports ``disconnected`` with ``refusal``.
        """
        return cls(blocked=refusal)

    def publication_page(
        self, page: observation.CataloguePage
    ) -> observation.CataloguePage:
        """Preserve last-known associations while the observer is refused.

        Returns
        -------
        CataloguePage
            For example, a refused poll cannot remove absent sessions.
        """
        return page if self.blocked is None else dc.replace(page, complete=False)

    def promote(self) -> None:
        """Mark initial reconciliation as complete for this generation."""
        self.state = "following"

    def report(self, summary: str | None = None) -> source_health.HealthReport:
        """Return the health write a source task should publish.

        Returns
        -------
        source_health.HealthReport
            The refusal if there is one, otherwise the phase with ``summary``.
        """
        if self.blocked is not None:
            return source_health.HealthReport("disconnected", self.blocked)
        return source_health.HealthReport(self.state, summary)

    def completed_report(
        self, summary: str | None = None
    ) -> source_health.HealthReport:
        """Return the report a completed reconciliation publishes.

        This names ``following`` without promoting the holder, so the caller
        can write it first and promote only once the write is acknowledged. A
        refused generation still reports ``disconnected``.

        Returns
        -------
        source_health.HealthReport
            The refusal, or ``following`` with ``summary``.
        """
        return dc.replace(self, state="following").report(summary)


async def publish_health(
    store: SourceLifecycle, generation: int, report: source_health.HealthReport
) -> None:
    """Persist one fully stated health report through the storage boundary.

    For example, a completed refresh publishes ``following`` with its warning,
    while a refused generation publishes ``disconnected`` with the refusal.
    A retryable storage fault surfaces as ``StorageUnavailableError`` for the
    caller's retry owner to handle.
    """
    await storage_call(store.health(report.state, generation, report.summary))


async def record_source_loss(
    store: SourceLifecycle,
    generation: int,
    summary: str,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
) -> None:
    """Persist the sanitized source-loss summary through bounded retries.

    For example, a storage retry reuses the same observer refusal.
    """
    await retry_lifecycle_write(
        "disconnected health",
        functools.partial(store.health, "disconnected", generation, summary),
        sleep,
    )


async def stop_if_confirmed(
    store: SourceLifecycle,
    generation: int,
    *,
    has_confirmed_generation: bool,
) -> None:
    """Avoid a stale stopped write after an unacknowledged generation.

    For example, cancellation after a lost generation acknowledgement leaves
    the committed connecting state visible as a partial outcome.
    """
    if not has_confirmed_generation:
        LOGGER.warning("Collector stopped health skipped; generation unconfirmed.")
        return
    try:
        await storage_call(store.health("stopped", generation))
    except StorageUnavailableError:
        LOGGER.warning("Collector stopped health could not be persisted.")


async def publish_refresh_failure(
    store: SourceLifecycle, generation: int, health: SourceHealth
) -> None:
    """Publish a transient storage fault without changing retry ownership.

    For example, a failed initial refresh retains the quiet catalogue phase.
    If the diagnostic write also fails, the caller still retries the page.
    """
    report = health.report("Catalogue storage unavailable; retrying.")
    try:
        await publish_health(store, generation, report)
    except StorageUnavailableError:
        LOGGER.warning("Catalogue storage warning could not be persisted.")


class StoreHealth:
    """Adapt a ``SourceLifecycle`` to the diagnostics port for one generation.

    For example, ``StoreHealth(store, 7)`` writes every reported diagnostic
    against generation 7 and translates a retryable database fault.

    >>> health = StoreHealth(store, 7)  # doctest: +SKIP
    """

    def __init__(self, store: SourceLifecycle, generation: int) -> None:
        """Bind one store and generation."""
        self._store = store
        self._generation = generation

    async def report(self, state: source_health.HealthState, summary: str) -> bool:
        """Record ``summary`` as the latest source error while keeping ``state``.

        A refresh can store the next startup phase just before the collector
        adopts it. The summary is then reported once more against that phase.

        A retryable database fault surfaces as ``StorageUnavailableError`` from
        the ``storage_call`` boundary, as everywhere else in the collector.

        Returns
        -------
        bool
            Whether either write was stored.
        """
        write = await storage_call(self._store.health(state, self._generation, summary))
        if write.superseded_by is not None:
            write = await storage_call(
                self._store.health(write.superseded_by, self._generation, summary)
            )
        return write.is_written
