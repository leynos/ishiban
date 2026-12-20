"""Application contract for one ordered, replayable provider stream source.

Collectors use this port to fence workers and resume from committed upstream
positions. Store.journal supplies the SQLite adapter implemented by
``ishiban.storage.source_journal.SourceJournal``. The local cursor returned by
ingest orders all sources and is never a resume sequence.
"""

import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.domain import Envelope


class SourceIdentityError(ValueError):
    """A source lacks an identity or conflicts with a registered workspace."""


class SupersededGenerationError(ValueError):
    """An older source worker must exit without attempting another generation."""


class ObservationJournal(typ.Protocol):
    """Own one provider's generation and replay positions in a workspace."""

    async def begin_generation(self) -> int:
        """Fence the previous worker for this provider only.

        Returns
        -------
        int
            The new generation to submit with every observation. For example,
            reconnecting the same source supersedes its previous token.
        """
        ...

    async def ingest(
        self, envelope: Envelope, generation: int, *, raw: bytes | None = None
    ) -> int:
        """Commit a validated event or recover the original Ishiban cursor.

        Parameters
        ----------
        envelope : Envelope
            Validated observation with upstream stream and sequence.
        generation : int
            Token returned by begin_generation for this source worker.
        raw : bytes or None, optional
            Original validated wire bytes, when available.

        Returns
        -------
        int
            The workspace cursor. For example, a retry can return an old cursor.

        Raises
        ------
        SourceIdentityError
            If the workspace, provider binding or replay identity is invalid.
        SupersededGenerationError
            If the worker is stale, even before returning a replay cursor.
        ValueError
            If the event version or session reference is invalid.
        RuntimeError
            If the journal store is uninitialized.
        """
        ...

    async def checkpoint(self, stream_id: str) -> int | None:
        """Return the highest accepted source sequence, including skipped snapshots.

        For example, a skipped second snapshot returns 2 with no new cursor.

        Parameters
        ----------
        stream_id : str
            Upstream stream identifier within this provider.

        Returns
        -------
        int or None
            The last accepted position, or None before any accepted event.
            A first attachment may check progress before registering a generation.

        Raises
        ------
        ValueError
            If the provider is bound to a different upstream workspace.
        RuntimeError
            If the journal store is uninitialized.
        """
        ...
