"""Absorb Lody's unversioned observer diagnostics without dropping the stream.

Lody writes ``{"type": "error", "error": "..."}`` lines into the observer
stream when a session room fails to sync, for example after a Streams 429.
The collector keeps reading while the child lives, because ending it would
only re-join every room and provoke the same rate limit again. Lody may still
end the stream itself after the error. The recorder remembers the last error,
so that exit is reported as :class:`UpstreamObserverError` with Lody's
headline, and ``ishiban.observer_backoff`` waits minutes rather than seconds.
Such a line carries no version, stream or sequence, so absorbing it cannot
hide a gap; every other malformed record still reaches ``decode_event``.

The collector and source adapter share the following diagnostic operations.

- ``ObserverErrorRecorder.record_summary`` rate-limits updates to the supplied
  health phase. ``log_source_failure`` logs transport failures and
  ``exit_error`` preserves the last refusal when the stream ends.
- ``StoreHealth`` binds the reporting port to the active generation.
- :func:`observer_error_summary` is a pure parser for one line.
- :class:`ObserverHealth` is the narrow port through which a diagnostic
  reaches health storage, so the recorder never imports a ``Store``.
- :class:`ObserverErrorRecorder` owns the once-a-minute policy. It logs and
  writes through :meth:`ObserverHealth.report`, and it never decides the
  collector's health state; the caller names that state explicitly.

``ishiban.collector`` owns the health writes: it passes the state that its own
lifecycle phase implies, so a diagnostic cannot promote ``catalogue_ready`` to
``following`` early.
"""

import re
import time
import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.protocol import MAX_LINE_BYTES, ProtocolError
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation_journal import SourceLifecycle
    from ishiban.source_health import HealthState

logger = diagnostics.get_logger(__name__)

RECORD_INTERVAL_SECONDS = 60.0
MAX_HEADLINE = 200


class UpstreamObserverError(ProtocolError):
    """The observer ended after Lody reported an error record in its stream."""


class _Diagnostic(msgspec.Struct, frozen=True):
    """The fields that distinguish a Lody diagnostic from a v1 envelope."""

    type: str
    error: str
    # msgspec decodes an absent field to UNSET and an explicit ``null`` to
    # ``None``. Keeping ``None`` in the union lets the guard below reject
    # ``null`` while still accepting a genuinely absent version.
    version: int | msgspec.UnsetType | None = msgspec.UNSET


def observer_error_summary(line: bytes) -> str | None:
    """Return a bounded summary of a Lody error line, or None otherwise.

    Only the headline before Lody's parenthesized context is kept, so request
    identifiers and room names stay out of collector health.

    >>> observer_error_summary(b'{"type":"error","error":"Sync failed: busy ({})"}')
    'Lody observer error: Sync failed: busy'
    >>> observer_error_summary(b'{"version":1,"type":"error","error":"x"}') is None
    True
    >>> observer_error_summary(b'{"version":null,"type":"error","error":"x"}') is None
    True

    Returns
    -------
    str or None
        A summary for collector health, or None for any other record.
    """
    if len(line) > MAX_LINE_BYTES:
        return None
    try:
        diagnostic = msgspec.json.decode(line, type=_Diagnostic)
    except msgspec.DecodeError:
        return None
    if diagnostic.type != "error" or diagnostic.version is not msgspec.UNSET:
        return None
    headline = diagnostic.error.split(" (", 1)[0].strip()[:MAX_HEADLINE]
    return f"Lody observer error: {headline or 'unspecified'}"


def source_failure_category(error: Exception) -> str:
    """Classify transport failures without logging or exposing private text.

    Returns
    -------
    str
        For example, a socket timeout yields ``TimeoutError``.
    """
    category = type(error).__name__
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", category):
        return category
    return "Exception"


def public_source_failure(error: Exception, *, is_primary: bool) -> Exception:
    """Keep a peer transport failure out of the primary adapter's diagnostics.

    Returns
    -------
    Exception
        For example, a peer socket failure exposes only its bounded class name.
    """
    if is_primary or isinstance(error, ProtocolError):
        return error
    category = source_failure_category(error)
    return ProtocolError(f"Source failure ({category}). Reconnecting.")


def map_source_failure(
    error: Exception, last_summary: str | None
) -> tuple[ProtocolError, str | None]:
    """Map an attachment failure to public health and an optional log category.

    Returns
    -------
    tuple[ProtocolError, str or None]
        For example, a socket failure after a refusal retains the refusal for
        backoff while exposing only the bounded socket error class for logging.
    """
    category = (
        None if isinstance(error, ProtocolError) else source_failure_category(error)
    )
    if last_summary is not None:
        return UpstreamObserverError(f"{last_summary}; observer exited."), category
    if category is None:
        return ProtocolError(str(error)), None
    return ProtocolError(f"Observer unavailable ({category}); reconnecting."), category


class ObserverHealth(typ.Protocol):
    """The collector health write a diagnostic needs, named as one operation.

    ``ishiban.collector`` implements this over its store, so the recorder holds
    a narrow port instead of a ``Store`` and the storage write is visible at
    the call site that owns the collector's lifecycle phase.

    An implementation translates its own retryable storage faults into
    :class:`StorageUnavailableError`, exactly as the collector's other
    boundaries do, so the recorder can treat a failed diagnostic write as
    best-effort without importing a database framework.
    """

    async def report(self, state: HealthState, summary: str) -> None:
        """Record ``summary`` as the latest source error while keeping ``state``.

        Raises
        ------
        StorageUnavailableError
            If the health write failed with a retryable database error.
        """
        ...


class ObserverErrorRecorder:
    """Log every Lody error line and surface at most one a minute as health.

    One instance belongs to one observer generation.

    >>> ObserverErrorRecorder(_health, 7, iter([0.0]).__next__)
    <ishiban.observer_diagnostics.ObserverErrorRecorder object at ...>
    """

    def __init__(
        self,
        health: ObserverHealth,
        generation: int,
        clock: cabc.Callable[[], float] = time.monotonic,
        *,
        log_suffix: str = "",
    ) -> None:
        """Record against ``generation`` using a monotonic ``clock``."""
        self._log_suffix = log_suffix
        self._health = health
        self._generation = generation
        self._clock = clock
        self._recorded_at: float | None = None
        self._last_summary: str | None = None

    @property
    def last_summary(self) -> str | None:
        """The most recent Lody headline seen in this generation, if any."""
        return self._last_summary

    def log_source_failure(self, category: str | None) -> None:
        """Log each classified transport failure, skipping protocol-only exits.

        For example, a refused stream can still record a socket teardown fault.
        """
        if category is not None:
            logger.warning(
                f"Observer source failed. error_class={category}{self._log_suffix}"
            )

    def exit_error(self, message: str) -> ProtocolError:
        """Describe the observer's end, naming Lody's error if one preceded it.

        For example, an exit after a Streams sync failure becomes
        ``UpstreamObserverError("Lody observer error: ...; observer exited.")``.

        Returns
        -------
        ProtocolError
            ``UpstreamObserverError`` after a Lody error record, otherwise a
            plain ``ProtocolError`` carrying ``message``.
        """
        failure, _ = map_source_failure(ProtocolError(message), self._last_summary)
        return failure

    async def record_summary(self, summary: str, *, state: HealthState) -> None:
        """Record an adapter-sanitized summary without parsing source bytes.

        For example, a second headline within one minute is logged only.
        """
        logger.warning(f"{summary}; still following the observer.{self._log_suffix}")
        self._last_summary = summary
        now = self._clock()
        is_due = (
            self._recorded_at is None
            or now - self._recorded_at >= RECORD_INTERVAL_SECONDS
        )
        if not is_due:
            return
        self._recorded_at = now
        await self._record(state, summary)

    async def _record(self, state: HealthState, summary: str) -> None:
        """Persist the diagnostic as best-effort collector health."""
        try:
            await self._health.report(state, summary)
        except StorageUnavailableError:
            logger.warning(
                f"Observer diagnostic health unavailable; continuing.{self._log_suffix}"
            )


class StoreHealth(ObserverHealth):
    """Adapt a ``SourceLifecycle`` to the diagnostics port for one generation.

    For example, ``StoreHealth(store, 7)`` writes every reported diagnostic
    against generation 7 and translates a retryable database fault.

    >>> health = StoreHealth(store, 7)  # doctest: +SKIP
    """

    def __init__(self, store: SourceLifecycle, generation: int) -> None:
        """Bind one store and generation."""
        self._store = store
        self._generation = generation

    async def report(self, state: HealthState, summary: str) -> None:
        """Record ``summary`` as the latest source error while keeping ``state``.

        A retryable database fault surfaces as ``StorageUnavailableError`` from
        the ``storage_call`` boundary, as everywhere else in the collector.
        """
        await storage_call(self._store.health(state, self._generation, summary))
