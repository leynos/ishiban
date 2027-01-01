"""Route public identities to independent, workspace-bound session readers.

The collector pins each peer generation in provider_sweep.py. The API binds
its readers in api_readers.py. SessionReads resolves
ownership through SessionQueries. ReadOperations supplies the identity, permit,
evidence and translation steps. ReadStatus separates available, partial and
empty results from absence, unsupported operations, failures and stale replies.
"""

import asyncio
import contextlib
import dataclasses as dc
import types
import typing as typ

from ishiban.domain import StorageUnavailableError
from ishiban.provider_read import Lookup, read_provider
from ishiban.provider_read import (
    UpstreamSessionMissingError as UpstreamSessionMissingError,
)
from ishiban.session_read_fence import ReadFence, capture_fence
from ishiban.session_read_results import (
    PollDeclinedError,
    PolledActivity,
    ReadEvents,
    ReadSummary,
    opened_activity,
)
from ishiban.session_read_results import ReadResult as ReadResult
from ishiban.session_read_results import ReadStatus as ReadStatus
from ishiban.session_read_results import public_activity as translate_activity
from ishiban.task_ownership import read_permit, source_read_scope

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain, session_read_ports, session_registry, task_ownership
    from ishiban.history_facts import SessionHistory


type ProviderReaders = cabc.Mapping[tuple[str, str], ReadCapabilities]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadCapabilities:
    """Offer independent operations bound to one upstream workspace."""

    activity: Lookup[domain.ObservedSession] | None = None
    agent: Lookup[domain.AgentDetails] | None = None
    recency: Lookup[domain.SessionShowMetadata] | None = None
    background: Lookup[bool] | None = None
    history: Lookup[SessionHistory] | None = None
    for_group: cabc.Callable[[task_ownership.ReadGroup], ReadCapabilities] | None = None


@dc.dataclass(frozen=True, slots=True)
class GenerationReads:
    """Keep one attachment's loader ownership and bound callbacks together."""

    group: task_ownership.ReadGroup
    reads: SessionReads


@contextlib.asynccontextmanager
async def scoped_provider_reads(
    base: SessionReads,
) -> cabc.AsyncIterator[GenerationReads]:
    """Bind each cached provider once without modifying the caller's readers.

    Yields
    ------
    GenerationReads
        Native and enrichment sweeps share one immutable callback map and
        the original read budget. Overlapping attachments drain independently,
        even when one factory fails before returning all its callbacks.
    """
    async with source_read_scope() as group:
        providers = types.MappingProxyType({
            key: ports.for_group(group) if ports.for_group is not None else ports
            for key, ports in base.providers.items()
        })
        yield GenerationReads(group, dc.replace(base, providers=providers))


async def _resolve_owner(
    queries: session_read_ports.SessionQueries,
    session_id: str,
    projection: domain.SessionProjection,
) -> session_registry.ExternalSessionRef | None:
    """Resolve only the registered owner of the requested public projection.

    Returns
    -------
    session_registry.ExternalSessionRef or None
        For example, a row for a different session cannot select a reader.
    """
    owner = await queries.owner(session_id)
    return owner if projection.session_id == session_id else None


@contextlib.asynccontextmanager
async def _bounded_read(
    semaphore: asyncio.Semaphore, seconds: float
) -> cabc.AsyncIterator[None]:
    """Share one deadline across the permit wait and the provider call.

    Yields
    ------
    None
        For example, a queued request can expire before entering the adapter.
    """
    async with asyncio.timeout(seconds), read_permit(semaphore):
        yield


def _polled(ports: ReadCapabilities) -> Lookup[PolledActivity] | None:
    """Select a provider's activity reader and mark what it returns.

    Returns
    -------
    Lookup or None
        None when the provider offers no activity.
    """
    read = ports.activity
    if read is None:
        return None

    async def answer(session_id: str, revision: int) -> PolledActivity | None:
        """Ask the provider once.

        Returns
        -------
        PolledActivity or None
            None when the provider has nothing to report.
        """
        session = await read(session_id, revision)
        return None if session is None else PolledActivity(session)

    return answer


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadOperations:
    """Supply the independent steps of an owner read without mutable state."""

    resolve_owner: cabc.Callable[
        [session_read_ports.SessionQueries, str, domain.SessionProjection],
        cabc.Awaitable[session_registry.ExternalSessionRef | None],
    ] = _resolve_owner
    bounded_read: cabc.Callable[
        [asyncio.Semaphore, float], contextlib.AbstractAsyncContextManager[None]
    ] = _bounded_read
    check_fence: cabc.Callable[
        [ReadFence, session_read_ports.SessionQueries],
        cabc.Awaitable[typ.Literal["generation", "evidence"] | None],
    ] = ReadFence.stale_reason
    public_activity: cabc.Callable[
        [ReadResult[domain.ObservedSession], str], ReadResult[domain.ObservedSession]
    ] = translate_activity


@dc.dataclass(frozen=True, slots=True)
class SessionReads:
    """Resolve public identities before entering an adapter's cache or process."""

    queries: session_read_ports.SessionQueries
    providers: ProviderReaders
    semaphore: asyncio.Semaphore = dc.field(
        default_factory=lambda: asyncio.Semaphore(4)
    )
    events: ReadEvents = dc.field(default_factory=ReadEvents, kw_only=True)
    timeout: float = 45.0
    generation: int | None = None
    operations: ReadOperations = dc.field(default_factory=ReadOperations, kw_only=True)
    source_budgets: cabc.Mapping[str, asyncio.Semaphore] = dc.field(
        default_factory=dict, kw_only=True
    )

    def isolated(self, *, slots: int, timeout: float) -> SessionReads:
        """Derive reads with their own budget, for example for long histories.

        Ownership, fences and events stay shared. Neither set of reads can use
        up the other's permits, including the permits of one source.

        Returns
        -------
        SessionReads
            Reads that allow ``slots`` at once and ``timeout`` seconds each.
        """
        return dc.replace(
            self,
            semaphore=asyncio.Semaphore(slots),
            source_budgets={},
            timeout=timeout,
        )

    async def lookup[T](
        self,
        session_id: str,
        projection: domain.SessionProjection,
        select: cabc.Callable[[ReadCapabilities], Lookup[T] | None],
        *,
        show: bool,
    ) -> ReadResult[T]:
        """Invoke the selected operation and reject stale or foreign facts.

        Set show for agent and recency reads to include message revisions.
        A callback can serve more than one capability with different fences.

        Returns
        -------
        ReadResult[T]
            For example, a disconnected provider cannot fall back to Lody.
        """
        basis = projection.activity_revision
        try:
            owner = await self.operations.resolve_owner(
                self.queries, session_id, projection
            )
        except StorageUnavailableError as error:
            self.events.binding_failure(self.queries.workspace_id, session_id, error)
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        if owner is None:
            return ReadResult(ReadStatus.MISSING, basis)
        try:
            result = await self._dispatch(owner, projection, select, show=show)
        except PollDeclinedError:
            return ReadResult(ReadStatus.DECLINED, basis)
        except StorageUnavailableError as error:
            self.events.storage_failure(owner, error)
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        summary = ReadSummary(result.status, result.reason, result.failure_category)
        self.events.finished(owner, summary, self.timeout)
        return result

    async def _dispatch[T](
        self,
        owner: session_registry.ExternalSessionRef,
        projection: domain.SessionProjection,
        select: cabc.Callable[[ReadCapabilities], Lookup[T] | None],
        *,
        show: bool,
    ) -> ReadResult[T]:
        """Choose a configured operation for the registered workspace.

        Returns
        -------
        ReadResult[T]
            For example, a missing reader is distinct from an unsupported operation.
        """
        readers = self.providers.get((
            owner.provider_instance,
            owner.upstream_workspace,
        ))
        if readers is None:
            return ReadResult(
                ReadStatus.UNAVAILABLE,
                projection.activity_revision,
                reason="provider_unavailable",
            )
        read = select(readers)
        if read is None:
            return ReadResult(
                ReadStatus.UNSUPPORTED,
                projection.activity_revision,
                reason="unsupported",
            )
        return await self._invoke(read, owner, projection, show=show)

    async def _invoke[T](
        self,
        read: Lookup[T],
        owner: session_registry.ExternalSessionRef,
        projection: domain.SessionProjection,
        *,
        show: bool,
    ) -> ReadResult[T]:
        """Check the captured owner and evidence revisions around the provider call.

        Returns
        -------
        ReadResult[T]
            For example, cancellation releases the permit and propagates.
        """
        basis = projection.activity_revision
        generation = self.generation
        if generation is None:
            generation = await self.queries.generation(owner)
        if generation is None:
            return ReadResult(
                ReadStatus.UNAVAILABLE, basis, reason="missing_generation"
            )
        fence = capture_fence(owner, projection, generation=generation, show=show)
        outcome = await self._read(read, owner, fence.revision, basis)
        reason = await self.operations.check_fence(fence, self.queries)
        if reason is not None:
            return ReadResult(ReadStatus.STALE, basis, reason=reason)
        return dc.replace(outcome, generation=fence.generation)

    async def _read[T](
        self,
        read: Lookup[T],
        owner: session_registry.ExternalSessionRef,
        revision: int,
        basis: int,
    ) -> ReadResult[T]:
        """Apply one deadline across the permit wait and the typed provider read.

        Returns
        -------
        ReadResult[T]
            For example, a timeout leaves the session unavailable. The caller
            still checks the captured generation before publishing any outcome.
        """
        budget = self.source_budgets.get(owner.provider_instance, self.semaphore)
        try:
            async with self.operations.bounded_read(budget, self.timeout):
                return await read_provider(read, owner, revision, basis)
        except TimeoutError:
            return ReadResult(ReadStatus.UNAVAILABLE, basis, reason="deadline")

    async def activity_result(
        self, session_id: str, projection: domain.SessionProjection
    ) -> ReadResult[domain.ObservedSession]:
        """Carry the captured generation through a lazy sidecar write.

        Returns
        -------
        ReadResult[domain.ObservedSession]
            For example, a peer's external ID becomes its public session ID.
        """
        result = await self.lookup(
            session_id, projection, lambda ports: ports.activity, show=False
        )
        return self.operations.public_activity(result, session_id)

    async def polled_activity(
        self, session_id: str, projection: domain.SessionProjection
    ) -> ReadResult[domain.ObservedSession]:
        """Read activity for a poll, which must also learn of ``unknown``.

        Returns
        -------
        ReadResult[domain.ObservedSession]
            Checked like ``activity_result`` in every other respect.
        """
        result = await self.lookup(session_id, projection, _polled, show=False)
        return self.operations.public_activity(opened_activity(result), session_id)
