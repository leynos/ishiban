"""Route public identities to independent, workspace-bound session readers.

ApiReaders.bind adds the original CLI to the HTTP provider map. The collector
uses provider_sweep.py to pin a generation for each sweep. SessionReads resolves
ownership through SessionQueries and checks journal generation and projection evidence
around each call. ReadStatus separates available, partial and empty results
from confirmed absence, unsupported operations, failures and stale responses.
"""

import asyncio
import dataclasses as dc
import typing as typ

import msgspec

from ishiban import session_read_diagnostics as report
from ishiban.observation import ProtocolError
from ishiban.read_failure import read_failure_category
from ishiban.session_read_fence import basis as read_basis
from ishiban.session_read_fence import capture_fence
from ishiban.session_read_results import ReadResult as ReadResult
from ishiban.session_read_results import ReadStatus as ReadStatus
from ishiban.session_read_results import classify, verified
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.task_ownership import read_permit

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain, session_read_ports


type Lookup[T] = cabc.Callable[[str, int], cabc.Awaitable[T | None]]
type ProviderReaders = cabc.Mapping[tuple[str, str], ReadCapabilities]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadCapabilities:
    """Offer independent operations bound to one upstream workspace."""

    activity: Lookup[domain.ObservedSession] | None = None
    agent: Lookup[domain.AgentDetails] | None = None
    recency: Lookup[domain.SessionShowMetadata] | None = None
    background: Lookup[bool] | None = None


class UpstreamSessionMissingError(LookupError):
    """Signal positive confirmation that the owner no longer has the session."""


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
            owner = await self.queries.owner(session_id)
        except StorageUnavailableError as error:
            report.binding_failure(self.queries.workspace_id, session_id, error)
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        if owner is None or projection.get("sessionId") != session_id:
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
        owner: ExternalSessionRef,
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
        reason = await fence.stale_reason(self.queries)
        if reason is not None:
            report.skipped(owner, reason)
            return ReadResult(ReadStatus.STALE, basis)
        return dc.replace(outcome, generation=fence.generation)

    async def _read[T](
        self, read: Lookup[T], owner: ExternalSessionRef, revision: int, basis: int
    ) -> ReadResult[T]:
        """Apply one deadline to the permit wait and provider call.

        Returns
        -------
        ReadResult[T]
            For example, a timeout leaves the session unavailable. The caller
            still checks the captured generation before publishing any outcome.
        """
        try:
            async with asyncio.timeout(self.timeout), read_permit(self.semaphore):
                value = verified(
                    await read(owner.external_id, revision), owner.external_id
                )
        except UpstreamSessionMissingError:
            return ReadResult(ReadStatus.MISSING, basis)
        except TimeoutError:
            report.provider_failure(owner, "deadline", timeout=self.timeout)
            value = None
        except (OSError, ProtocolError, msgspec.DecodeError) as error:
            category = read_failure_category(error)
            report.provider_failure(owner, category)
            return ReadResult(ReadStatus.UNAVAILABLE, basis, failure_category=category)
        if value is None:
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        return ReadResult(classify(value), basis, value)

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
        if result.value is None:
            return result
        public = msgspec.structs.replace(result.value, session_id=session_id)
        return dc.replace(result, value=public)


@dc.dataclass(frozen=True, slots=True)
class ApiReaders:
    """Bind one legacy selector and optional caller-owned provider ports."""

    workspace_slug: str | None = None
    providers: ProviderReaders = dc.field(default_factory=dict)

    def bind(
        self, queries: session_read_ports.SessionQueries, legacy: ReadCapabilities
    ) -> SessionReads:
        """Retain the CLI as the sole owner of legacy sessions.

        Returns
        -------
        SessionReads
            For example, an empty configuration routes only legacy reads.
        """
        key = (LEGACY_PROVIDER, queries.workspace_id)
        return SessionReads(queries, {**self.providers, key: legacy})
