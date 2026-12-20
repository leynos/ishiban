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
import typing as typ

from ishiban import session_read_diagnostics as report
from ishiban.domain import StorageUnavailableError
from ishiban.provider_read import Lookup, read_provider
from ishiban.provider_read import (
    UpstreamSessionMissingError as UpstreamSessionMissingError,
)
from ishiban.session_read_fence import ReadFence, capture_fence
from ishiban.session_read_fence import basis as read_basis
from ishiban.session_read_results import ReadResult as ReadResult
from ishiban.session_read_results import ReadStatus as ReadStatus
from ishiban.session_read_results import public_activity as translate_activity
from ishiban.task_ownership import read_permit

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain, session_read_ports, session_registry


type ProviderReaders = cabc.Mapping[tuple[str, str], ReadCapabilities]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadCapabilities:
    """Offer independent operations bound to one upstream workspace."""

    activity: Lookup[domain.ObservedSession] | None = None
    agent: Lookup[domain.AgentDetails] | None = None
    recency: Lookup[domain.SessionShowMetadata] | None = None
    background: Lookup[bool] | None = None


async def _resolve_owner(
    queries: session_read_ports.SessionQueries,
    session_id: str,
    projection: dict[str, object],
) -> session_registry.ExternalSessionRef | None:
    """Resolve only the registered owner of the requested public projection.

    Returns
    -------
    session_registry.ExternalSessionRef or None
        For example, a row for a different session cannot select a reader.
    """
    owner = await queries.owner(session_id)
    return owner if projection.get("sessionId") == session_id else None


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


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadOperations:
    """Supply the independent steps of an owner read without mutable state."""

    resolve_owner: cabc.Callable[
        [session_read_ports.SessionQueries, str, dict[str, object]],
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
    timeout: float = 45.0
    generation: int | None = None
    operations: ReadOperations = dc.field(default_factory=ReadOperations, kw_only=True)

    async def lookup[T](
        self,
        session_id: str,
        projection: dict[str, object],
        select: cabc.Callable[[ReadCapabilities], Lookup[T] | None],
    ) -> ReadResult[T]:
        """Invoke just the requested operation and reject stale or foreign facts.

        Returns
        -------
        ReadResult[T]
            For example, a disconnected provider cannot fall back to Lody.
        """
        basis = read_basis(projection)
        try:
            owner = await self.operations.resolve_owner(
                self.queries, session_id, projection
            )
        except StorageUnavailableError as error:
            report.binding_failure(self.queries.workspace_id, session_id, error)
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        if owner is None:
            return ReadResult(ReadStatus.MISSING, basis)
        key = (owner.provider_instance, owner.upstream_workspace)
        readers = self.providers.get(key)
        if readers is None:
            report.skipped(owner, "provider_unavailable")
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        read = select(readers)
        if read is None:
            report.skipped(owner, "unsupported")
            return ReadResult(ReadStatus.UNSUPPORTED, basis)
        show = read is readers.recency or read is readers.agent
        try:
            return await self._invoke(read, owner, projection, show=show)
        except StorageUnavailableError as error:
            report.storage_failure(owner, error)
            return ReadResult(ReadStatus.UNAVAILABLE, basis)

    async def _invoke[T](
        self,
        read: Lookup[T],
        owner: session_registry.ExternalSessionRef,
        projection: dict[str, object],
        *,
        show: bool,
    ) -> ReadResult[T]:
        """Check the captured owner and evidence revisions around the provider call.

        Returns
        -------
        ReadResult[T]
            For example, cancellation releases the permit and propagates.
        """
        basis = read_basis(projection)
        generation = self.generation
        if generation is None:
            generation = await self.queries.generation(owner)
        if generation is None:
            report.skipped(owner, "missing_generation")
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        fence = capture_fence(owner, projection, generation=generation, show=show)
        outcome = await self._read(read, owner, fence.revision, basis)
        reason = await self.operations.check_fence(fence, self.queries)
        if reason is not None:
            report.skipped(owner, reason)
            return ReadResult(ReadStatus.STALE, basis)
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
        try:
            async with self.operations.bounded_read(self.semaphore, self.timeout):
                return await read_provider(read, owner, revision, basis)
        except TimeoutError:
            report.provider_failure(owner, "deadline", timeout=self.timeout)
            return ReadResult(ReadStatus.UNAVAILABLE, basis)

    async def activity(
        self, session_id: str, projection: dict[str, object]
    ) -> domain.ObservedSession | None:
        """Translate a verified external identity before projection.

        Returns
        -------
        domain.ObservedSession or None
            For example, a local observation retains its assigned public UUID.
        """
        return (await self.activity_result(session_id, projection)).value

    async def activity_result(
        self, session_id: str, projection: dict[str, object]
    ) -> ReadResult[domain.ObservedSession]:
        """Carry the captured generation through a lazy sidecar write.

        Returns
        -------
        ReadResult[domain.ObservedSession]
            For example, a peer's external ID becomes its public session ID.
        """
        result = await self.lookup(session_id, projection, lambda ports: ports.activity)
        return self.operations.public_activity(result, session_id)
