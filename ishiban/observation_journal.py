"""Application contract for one ordered, replayable provider stream source.

Collectors use this port to fence workers and resume from committed upstream
positions. Store.journal supplies the SQLite adapter implemented by
``ishiban.storage.source_journal.SourceJournal``. The local cursor returned by
ingest orders all sources and is never a resume sequence.
"""

import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.domain import CatalogueEntry, Envelope
    from ishiban.observation import CataloguePage
    from ishiban.source_health import HealthState, HealthWrite


type SourceReason = typ.Literal[
    "missing_identity",
    "foreign_workspace",
    "stale_generation",
    "unregistered_source",
    "disabled_source",
]


class SourceError(ValueError):
    """Describe a rejected source operation independently of its transport."""

    def __init__(
        self,
        reason: SourceReason,
        *,
        supplied: int | None = None,
        active: int | None = None,
    ) -> None:
        """Retain only the reason and known source generations.

        For example, a foreign workspace can be rejected before reading the
        active generation, leaving ``active`` unset.
        """
        super().__init__(reason)
        self.reason = reason
        self.supplied = supplied
        self.active = active


class SourceIdentityError(SourceError):
    """A source lacks an identity or conflicts with a registered workspace."""


class SupersededGenerationError(SourceError):
    """An older source worker must exit without attempting another generation."""


class SourceLifecycle(typ.Protocol):
    """Accept primary and peer collector writes through one generation fence."""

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

    async def catalogue(self, entry: CatalogueEntry, generation: int) -> int | None:
        """Publish one owned catalogue entry under its source fence."""
        ...

    async def health(
        self, state: HealthState, generation: int, error: str | None = None
    ) -> HealthWrite:
        """Persist a source health transition independently of session evidence."""
        ...


class ObservationJournal(SourceLifecycle, typ.Protocol):
    """Extend collector writes with source-specific progress and reservations."""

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

    async def reserve_catalogue_identities(
        self, page: CataloguePage, generation: int
    ) -> CataloguePage:
        """Write family reservations under the shared journal lock.

        Returns
        -------
        CataloguePage
            For example, a child reuses its parent's reserved public ID.

        Raises
        ------
        SupersededGenerationError
            If a replacement worker owns the source before a reservation.
        """
        ...
