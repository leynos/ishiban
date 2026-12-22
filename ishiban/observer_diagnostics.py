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

import enum
import time
import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.diagnostics import source_failure_category
from ishiban.protocol import MAX_LINE_BYTES, ProtocolError
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation_journal import SourceLifecycle
    from ishiban.source_health import HealthState

logger = diagnostics.get_logger(__name__)

RECORD_INTERVAL_SECONDS = 60.0
MAX_HEADLINE = 200


class ObserverKind(enum.Enum):
    """Identify the configured adapter independently of the source role."""

    LODY = enum.auto()
    INJECTED = enum.auto()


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


class _StreamsContext(msgspec.Struct, frozen=True):
    """Safe nested Streams error classification fields emitted by Lody."""

    status: int | None = None
    original_code: str | None = msgspec.field(default=None, name="originalCode")


class _ErrorContext(msgspec.Struct, frozen=True):
    """Allowlisted subset of Lody's parenthesized JSON error context."""

    status: int | None = None
    original_code: str | None = msgspec.field(default=None, name="originalCode")
    streams_context: _StreamsContext | None = msgspec.field(
        default=None, name="streamsContext"
    )


_MIN_HTTP_STATUS = 100
_MAX_HTTP_STATUS = 599
_RECOGNIZED_CODES = frozenset({
    "rate_limited",
    "server_error",
    "unavailable",
    "timeout",
    "unauthorized",
    "forbidden",
    "not_found",
    "conflict",
    "bad_request",
    "internal",
})


def _is_http_status(value: object) -> typ.TypeGuard[int]:
    """Return True only for a non-boolean integer HTTP status code.

    Returns
    -------
    bool
        Whether ``value`` is a non-boolean integer between 100 and 599.
    """
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and _MIN_HTTP_STATUS <= value <= _MAX_HTTP_STATUS
    )


def _decode_error_context(raw_error: str) -> _ErrorContext | None:
    """Decode Lody's bounded parenthesized JSON error context, if present.

    Returns
    -------
    _ErrorContext or None
        Allowlisted fields when valid JSON sits in trailing parentheses.
    """
    if " (" not in raw_error:
        return None
    candidate = raw_error.split(" (", 1)[1].rstrip()
    if not candidate.endswith(")") or len(candidate) > MAX_LINE_BYTES:
        return None
    try:
        return msgspec.json.decode(candidate[:-1], type=_ErrorContext)
    except msgspec.DecodeError:
        return None


def _safe_context_suffix(raw_error: str) -> str:
    """Extract only HTTP status and recognized code from parenthesized JSON.

    Arbitrary strings, request IDs, room IDs, session IDs, URLs, and malformed
    or oversized payloads are discarded so the caller falls back to the bare
    headline.

    Returns
    -------
    str
        Formatted suffix such as ``" (HTTP 429, rate_limited)"``, or ``""``.
    """
    context = _decode_error_context(raw_error)
    if context is None:
        return ""
    nested = context.streams_context
    raw_status = (
        nested.status
        if nested is not None and _is_http_status(nested.status)
        else context.status
    )
    raw_code = (
        nested.original_code
        if nested is not None
        and isinstance(nested.original_code, str)
        and nested.original_code in _RECOGNIZED_CODES
        else context.original_code
    )
    parts: list[str] = []
    if _is_http_status(raw_status):
        parts.append(f"HTTP {raw_status}")
    if isinstance(raw_code, str) and raw_code in _RECOGNIZED_CODES:
        parts.append(raw_code)
    return f" ({', '.join(parts)})" if parts else ""


def observer_error_summary(line: bytes) -> str | None:
    r"""Return a bounded summary of a Lody error line, or None otherwise.

    Only the headline and allowlisted HTTP status / recognized error code from
    Lody's parenthesized context are kept, so request identifiers, room names,
    session IDs, URLs, and arbitrary upstream text stay out of collector health.

    >>> observer_error_summary(b'{"type":"error","error":"Sync failed: busy ({})"}')
    'Lody observer error: Sync failed: busy'
    >>> observer_error_summary(
    ...     b'{"type":"error","error":"Streams sync failed: server_error '
    ...     b'({\\"requestId\\":\\"r-1\\",\\"streamsContext\\":'
    ...     b'{\\"status\\":429,\\"originalCode\\":\\"rate_limited\\"}})"}'
    ... )
    'Lody observer error: Streams sync failed: server_error (HTTP 429, rate_limited)'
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
    suffix = _safe_context_suffix(diagnostic.error)
    limit = max(0, MAX_HEADLINE - len(suffix))
    headline = diagnostic.error.split(" (", 1)[0].strip()[:limit].rstrip()
    return f"Lody observer error: {headline or 'unspecified'}{suffix}"


def source_loss_summary(error: Exception, kind: ObserverKind) -> str:
    """Render disconnected health without exposing private transport details.

    Returns
    -------
    str
        For example, an injected primary gets the same neutral wording as a peer.
    """
    if isinstance(error, ProtocolError):
        return str(error)
    category = source_failure_category(error)
    if kind is ObserverKind.LODY:
        return f"Lody source failure ({category}); reconnecting."
    return f"Source failure ({category}). Reconnecting."


def refusal_warning(kind: ObserverKind, wait: float, suffix: str) -> str:
    """Format a reconnect warning with the pre-sanitized diagnostic suffix.

    Returns
    -------
    str
        For example, injected observers identify themselves only as Source.
    """
    label = "Lody" if kind is ObserverKind.LODY else "Source"
    return f"{label} refused the observer; reconnecting in {int(wait)} s.{suffix}"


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

    def exit_error(self, kind: ObserverKind) -> ProtocolError:
        """Describe an adapter exit, preserving any preceding refusal.

        For example, an exit after a Streams sync failure becomes
        ``UpstreamObserverError("Lody observer error: ...; observer exited.")``.

        Returns
        -------
        ProtocolError
            ``UpstreamObserverError`` after a Lody error record, otherwise a
            plain ``ProtocolError`` with the adapter's replay guidance.
        """
        message = (
            "Observer exited; historical gaps cannot be replayed upstream."
            if kind is ObserverKind.LODY
            else "Observer exited."
        )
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
