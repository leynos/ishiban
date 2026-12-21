"""Validate durable provider identity before accepting journal progress.

The SourceJournal adapter and JournalWriter use this transaction-scoped check.
Rejections expose a fixed reason to callers and bounded diagnostics to the
collector. No upstream payload or raw workspace identifier enters the log.
"""

import contextlib
import dataclasses as dc
import typing as typ

import sqlalchemy as sa

from ishiban import diagnostics
from ishiban.observation_journal import (
    SourceError,
    SourceIdentityError,
    SourceReason,
    SupersededGenerationError,
)
from ishiban.source_health import SourceGeneration
from ishiban.source_policy import owns_collector
from ishiban.storage.health_queries import require_collector
from ishiban.storage.models import source_generations

type SourceOperation = typ.Literal[
    "begin_generation",
    "ingest",
    "checkpoint",
    "current_generation",
    "native_provenance",
    "publish",
]

MAX_REJECTIONS = 2_147_483_647

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.domain import Envelope
    from ishiban.session_registry import ExternalSessionRef
    from ishiban.storage.journal_writer import ValidatedEnvelope


@dc.dataclass(frozen=True, slots=True)
class SourceRejection:
    """Describe a failed fence check using only safe correlation tags."""

    operation: SourceOperation
    reason: SourceReason
    provider_tag: str
    workspace_tag: str
    supplied: int | None
    active: int | None
    rejected: int | None = None

    def __str__(self) -> str:
        """Include a bucket count only after a command reports the failure.

        Returns
        -------
        str
            For example, a report has no count until the sink receives it.
        """
        message = (
            f"operation=source.{self.operation} reason={self.reason} "
            f"provider_tag={self.provider_tag} workspace_tag={self.workspace_tag} "
            f"supplied={self.supplied} active={self.active}"
        )
        if self.rejected is None:
            return message
        return f"{message} bucket={self.provider_tag[0]} rejected={self.rejected}"


def _warn(report: SourceRejection) -> None:
    """Send a counted rejection to the collector's configured diagnostic sink."""
    diagnostics.get_logger(diagnostics.COLLECTOR).warning(str(report))


@dc.dataclass(slots=True)
class SourceRejections:
    """Count refused commands across the journal handles owned by one Store."""

    sink: cabc.Callable[[SourceRejection], None] = _warn
    _counts: dict[tuple[str, SourceReason], int] = dc.field(
        default_factory=dict, init=False
    )

    @contextlib.contextmanager
    def command(
        self, fence: SourceFence, operation: SourceOperation
    ) -> cabc.Iterator[None]:
        """Report one source rejection when a journal command unwinds.

        Yields
        ------
        None
            For example, wrap ingestion outside its transaction so rollback
            finishes before the diagnostic is emitted.

        Raises
        ------
        SourceError
            If the command rejects the source identity or generation.
        """
        try:
            yield
        except SourceError as error:
            # A foreign implementation may raise an untyped failure. Never
            # promote arbitrary exception text to a diagnostic or a bucket.
            if error.reason in typ.get_args(SourceReason.__value__):
                report = fence.rejection(operation, error)
                key = (report.provider_tag[0], report.reason)
                count = min(MAX_REJECTIONS, self._counts.get(key, 0) + 1)
                self._counts[key] = count
                self.sink(dc.replace(report, rejected=count))
            raise


@dc.dataclass(frozen=True, slots=True)
class SourceFence:
    """Identify a single provider binding inside a workspace transaction."""

    workspace_id: str
    provider_instance: str
    upstream_workspace: str

    async def current_generation(self, connection: AsyncConnection) -> int | None:
        """Read a validated binding without starting a worker.

        Returns
        -------
        int or None
            For example, an unconnected peer has no active generation.
        """
        if owns_collector(self.provider_instance):
            row = await require_collector(connection, self.workspace_id)
            return int(row["generation"])
        source = await self.bound_generation(connection)
        return source.current if source else None

    def validate_binding(self) -> None:
        """Keep the legacy provider pinned to the original workspace.

        Raises
        ------
        SourceIdentityError
            If a handle lacks an identity or redirects the legacy workspace.
        """
        if not self.provider_instance or not self.upstream_workspace:
            raise SourceIdentityError("missing_identity")
        if (
            owns_collector(self.provider_instance)
            and self.upstream_workspace != self.workspace_id
        ):
            raise SourceIdentityError("foreign_workspace")

    def validate_envelope(self, envelope: Envelope, generation: int) -> None:
        """Check the replay identity before opening the write transaction.

        Raises
        ------
        SourceIdentityError
            For example, a stream from another workspace cannot be acknowledged.
        """
        if envelope.workspace_id != self.upstream_workspace:
            raise SourceIdentityError("foreign_workspace", supplied=generation)
        if not envelope.stream_id:
            raise SourceIdentityError("missing_identity", supplied=generation)

    def rejection(
        self, operation: SourceOperation, error: SourceError
    ) -> SourceRejection:
        """Describe an invalid operation without logging or counting it.

        Returns
        -------
        SourceRejection
            For example, a stale worker gets the reason and both generations.
        """
        return SourceRejection(
            operation,
            error.reason,
            diagnostics.identity_tag(self.provider_instance),
            diagnostics.identity_tag(self.workspace_id),
            error.supplied,
            error.active,
        )

    async def bound_generation(
        self, connection: AsyncConnection, *, supplied: int | None = None
    ) -> SourceGeneration | None:
        """Read the registered generation and phase without applying a command.

        Returns
        -------
        SourceGeneration or None
            For example, disabled attachments retain readable checkpoints.

        Raises
        ------
        SourceIdentityError
            If the stored workspace differs from the handle's workspace.
        """
        query = sa.select(source_generations).filter_by(
            workspace_id=self.workspace_id, provider_instance=self.provider_instance
        )
        row = (await connection.execute(query)).mappings().one_or_none()
        if row is None:
            return None
        if row["upstream_workspace"] != self.upstream_workspace:
            raise SourceIdentityError("foreign_workspace", supplied=supplied)
        return SourceGeneration(int(row["generation"]), row["state"])


async def require_current_source(
    connection: AsyncConnection,
    current: sa.RowMapping,
    incoming: ValidatedEnvelope,
    generation: int,
) -> None:
    """Fence every observation before JournalWriter acknowledges a replay.

    For example, a secondary worker checks its own generation even when the
    default collector has already advanced. A newer worker's generation
    propagates SupersededGenerationError.

    Parameters
    ----------
    connection : AsyncConnection
        Transaction that will perform replay lookup and projection.
    current : sqlalchemy.RowMapping
        Current collector state for the destination workspace.
    incoming : ValidatedEnvelope
        Provider and original upstream identity before translation.
    generation : int
        Worker generation captured at connection time.

    Raises
    ------
    SourceIdentityError
        If this source has no generation or the workspace does not match.
    SupersededGenerationError
        If a disabled worker attempts to ingest even a duplicate event.
    """
    provider = incoming.provider_instance
    fence = SourceFence(
        current["workspace_id"], provider, incoming.envelope.workspace_id
    )
    if owns_collector(provider):
        require_generation(generation, int(current["generation"]))
        return
    source = await fence.bound_generation(connection, supplied=generation)
    if source is None:
        raise SourceIdentityError("unregistered_source", supplied=generation)
    if source.writable is None:
        raise SupersededGenerationError(
            "disabled_source", supplied=generation, active=source.generation
        )
    require_generation(generation, source.generation)


def require_generation(supplied: int, active: int | None) -> None:
    """Check a worker token against the source generation read in the transaction.

    Raises
    ------
    SupersededGenerationError
        For example, a replaced worker cannot publish an old catalogue.
    """
    if supplied != active:
        raise SupersededGenerationError(
            "stale_generation", supplied=supplied, active=active
        )


async def read_generation(
    engine: AsyncEngine,
    require_initialized: cabc.Callable[[], None],
    workspace_id: str,
    owner: ExternalSessionRef,
) -> int | None:
    """Read an owner fence without granting access to journal commands.

    Returns
    -------
    int or None
        For example, an unconnected peer has no generation.
    """
    require_initialized()
    fence = SourceFence(workspace_id, owner.provider_instance, owner.upstream_workspace)
    fence.validate_binding()
    async with engine.connect() as connection:
        return await fence.current_generation(connection)
