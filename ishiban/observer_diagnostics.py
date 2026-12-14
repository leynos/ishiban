"""Absorb Lody's unversioned observer diagnostics without dropping the stream.

Lody writes ``{"type": "error", "error": "..."}`` lines into the observer
stream when one session room fails to sync, for example after a Streams 429.
The observer keeps running and retries the room itself, so ending the child
would only re-join every room and provoke the same rate limit again. Such a
line carries no version, stream or sequence, so absorbing it cannot hide a
gap; every other malformed record still reaches ``decode_event``.
"""

import logging
import time
import typing as typ

import msgspec

from ishiban.protocol import MAX_LINE_BYTES
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage import Store

logger = logging.getLogger(__name__)

RECORD_INTERVAL_SECONDS = 60.0
_MAX_HEADLINE = 200


class _Diagnostic(msgspec.Struct, frozen=True):
    """The fields that distinguish a Lody diagnostic from a v1 envelope."""

    type: str
    error: str
    version: int | None = None


def observer_error_summary(line: bytes) -> str | None:
    """Return a bounded summary of a Lody error line, or None otherwise.

    Only the headline before Lody's parenthesized context is kept, so request
    identifiers and room names stay out of collector health.

    >>> observer_error_summary(b'{"type":"error","error":"Sync failed: busy ({})"}')
    'Lody observer error: Sync failed: busy'
    >>> observer_error_summary(b'{"version":1,"type":"error","error":"x"}') is None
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
    if diagnostic.type != "error" or diagnostic.version is not None:
        return None
    headline = diagnostic.error.split(" (", 1)[0].strip()[:_MAX_HEADLINE]
    return f"Lody observer error: {headline or 'unspecified'}"


class ObserverErrorRecorder:
    """Log every Lody error line and surface at most one a minute as health.

    One instance belongs to one observer generation.
    """

    def __init__(
        self,
        store: Store,
        generation: int,
        clock: cabc.Callable[[], float] = time.monotonic,
    ) -> None:
        """Record against ``generation`` using a monotonic ``clock``."""
        self._store = store
        self._generation = generation
        self._clock = clock
        self._recorded_at: float | None = None

    async def absorb(self, line: bytes, *, is_following: bool) -> bool:
        """Consume ``line`` if it is a Lody diagnostic, for example a 429.

        ``is_following`` selects the health state to keep: ``following`` once
        the catalogue is ready, otherwise ``connecting``.

        Returns
        -------
        bool
            True when the line was a diagnostic and must not be decoded.
        """
        summary = observer_error_summary(line)
        if summary is None:
            return False
        logger.warning("%s; still following the observer.", summary)
        now = self._clock()
        is_due = (
            self._recorded_at is None
            or now - self._recorded_at >= RECORD_INTERVAL_SECONDS
        )
        if is_due:
            self._recorded_at = now
            await self._record(summary, "following" if is_following else "connecting")
        return True

    async def _record(self, summary: str, state: str) -> None:
        """Persist the diagnostic as best-effort collector health."""
        try:
            await storage_call(self._store.health(state, self._generation, summary))
        except StorageUnavailableError:
            logger.warning("Observer diagnostic health unavailable; continuing.")
