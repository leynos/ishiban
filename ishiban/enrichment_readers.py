"""Adapt injected and owned Lody readers to explicit enrichment evidence ports."""

import contextlib
import typing as typ

from ishiban.session_show import (
    SessionShowMetadata,
    SessionShowReader,
    ShowReadEvidence,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain
    from ishiban.lazy_activity import LazyActivity

type ActivityReader = cabc.Callable[
    [str, int, int | None], cabc.Awaitable[domain.ObservedSession | None]
]
type ShowReader = cabc.Callable[
    [str, int, ShowReadEvidence], cabc.Awaitable[SessionShowMetadata | None]
]
type ActivityReadPort = ActivityReader
type ShowReadPort = ShowReader
type OwnedReaders = tuple[LazyActivity, SessionShowReader]


@contextlib.asynccontextmanager
async def closing_readers(readers: OwnedReaders) -> cabc.AsyncIterator[None]:
    """Close every owned reader, continuing past a failing close.

    Yields
    ------
    None
        Control while both readers remain open for the sweep lifetime.
    """
    async with contextlib.AsyncExitStack() as stack:
        for reader in readers:
            stack.push_async_callback(reader.close)
        yield


class _MissingReaderError(RuntimeError):
    """A selected sweep read has neither an injected nor an owned reader."""


def _activity_port(
    injected: ActivityReader | None,
    pair: OwnedReaders | None,
) -> ActivityReadPort:
    """Adapt an injected or owned activity reader to the evidence port.

    Returns
    -------
    ActivityReadPort
        A reader that accepts the captured execution fence.
    """

    async def read(
        session_id: str, basis: int, evidence: int | None
    ) -> domain.ObservedSession | None:
        """Use the injected reader or the generation-owned cache.

        Returns
        -------
        ObservedSession or None
            Persisted activity or unavailable evidence.

        Raises
        ------
        _MissingReaderError
            Neither reader was supplied for the selected candidate.
        """
        if injected is not None:
            return await injected(session_id, basis, evidence)
        if pair is None:
            raise _MissingReaderError("activity")
        return await pair[0].read(session_id, basis, catalogue_revision=evidence)

    return read


def _show_port(
    injected: ShowReader | None,
    explicit: ShowReadPort | None,
    pair: OwnedReaders | None,
) -> ShowReadPort:
    """Prefer the explicit evidence port before injected or owned show reads.

    Returns
    -------
    ShowReadPort
        A reader that accepts the captured message evidence.
    """

    async def read(
        session_id: str, basis: int, evidence: ShowReadEvidence
    ) -> SessionShowMetadata | None:
        """Use the selected show reader with its supported evidence.

        Returns
        -------
        SessionShowMetadata or None
            Verified history metadata or unavailable evidence.

        Raises
        ------
        _MissingReaderError
            Neither reader was supplied for the selected candidate.
        """
        if explicit is not None:
            return await explicit(session_id, basis, evidence)
        if injected is not None:
            return await injected(session_id, basis, evidence)
        if pair is None:
            raise _MissingReaderError("session-show")
        return await pair[1].read(session_id, basis, evidence=evidence)

    return read
