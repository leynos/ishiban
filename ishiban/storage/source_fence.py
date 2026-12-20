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
from ishiban.observation_journal import SourceIdentityError, SupersededGenerationError
from ishiban.storage.models import source_generations
from ishiban.storage.source_policy import owns_collector

MAX_REJECTIONS = 2_147_483_647

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.storage.journal_writer import ValidatedEnvelope

    type Operation = typ.Literal["bind", "begin_generation", "ingest", "checkpoint"]
    type Reason = typ.Literal[
        "missing_identity",
        "foreign_workspace",
        "stale_generation",
        "unregistered_source",
    ]


@dc.dataclass(frozen=True, slots=True)
class SourceRejection:
    """Describe a failed fence check using only safe correlation tags."""

    operation: Operation
    reason: Reason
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
            For example, a failed checkpoint has no rejection count.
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
    _counts: dict[tuple[str, Reason], int] = dc.field(default_factory=dict, init=False)

    @contextlib.contextmanager
    def command(self) -> cabc.Iterator[None]:
        """Report one source rejection when a journal command unwinds.

        Yields
        ------
        None
            For example, wrap ingestion outside its transaction so rollback
            finishes before the diagnostic is emitted.

        Raises
        ------
        SourceIdentityError
            If a command lacks the expected source identity.
        SupersededGenerationError
            If another worker has taken ownership.
        """
        try:
            yield
        except (SourceIdentityError, SupersededGenerationError) as error:
            match error.args:
                case (SourceRejection() as report,):
                    # One hexadecimal digit bounds cardinality to 16 per reason.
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

    def validate_binding(self) -> None:
        """Keep the legacy provider pinned to the original workspace.

        Raises
        ------
        SourceIdentityError
            If a handle lacks an identity or redirects the legacy workspace.
        """
        if not self.provider_instance or not self.upstream_workspace:
            raise SourceIdentityError(self.rejection("bind", "missing_identity"))
        if (
            owns_collector(self.provider_instance)
            and self.upstream_workspace != self.workspace_id
        ):
            raise SourceIdentityError(self.rejection("bind", "foreign_workspace"))

    def rejection(
        self,
        operation: Operation,
        reason: Reason,
        *,
        supplied: int | None = None,
        active: int | None = None,
    ) -> SourceRejection:
        """Describe an invalid operation without logging or counting it.

        Returns
        -------
        SourceRejection
            For example, a stale worker gets the reason and both generations.
        """
        return SourceRejection(
            operation,
            reason,
            diagnostics.identity_tag(self.provider_instance),
            diagnostics.identity_tag(self.workspace_id),
            supplied,
            active,
        )

    async def bound_generation(
        self, connection: AsyncConnection, operation: Operation
    ) -> int | None:
        """Check the pinned workspace before serving progress or replay.

        Returns
        -------
        int or None
            For example, a first attachment has no registered generation.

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
            raise SourceIdentityError(self.rejection(operation, "foreign_workspace"))
        return int(row["generation"])


async def require_current_source(
    connection: AsyncConnection,
    current: sa.RowMapping,
    incoming: ValidatedEnvelope,
    generation: int,
) -> None:
    """Fence every observation before JournalWriter acknowledges a replay.

    For example, a secondary worker checks its own generation even when the
    default collector has already advanced.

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
        If a newer worker already owns the generation.
    """
    provider = incoming.provider_instance
    fence = SourceFence(
        current["workspace_id"], provider, incoming.envelope.workspace_id
    )
    active = (
        int(current["generation"])
        if owns_collector(provider)
        else await fence.bound_generation(connection, "ingest")
    )
    if active is None:
        raise SourceIdentityError(
            fence.rejection("ingest", "unregistered_source", supplied=generation)
        )
    if active != generation:
        raise SupersededGenerationError(
            fence.rejection(
                "ingest", "stale_generation", supplied=generation, active=active
            )
        )
