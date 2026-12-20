"""Route public identities to independent, workspace-bound session readers.

ApiReaders.bind adds the original CLI to the HTTP provider map. The collector
uses provider_sweep.py to pin a generation for each sweep. SessionReads resolves
ownership in the store and checks journal generation and projection evidence
around each call. ReadStatus separates available, partial and empty results
from confirmed absence, unsupported operations, failures and stale responses.
"""

import asyncio
import dataclasses as dc
import enum
import logging
import typing as typ

import msgspec

from ishiban.diagnostics import identity_tag
from ishiban.domain import (
    AgentDetails,
    ObservedSession,
    SessionShowMetadata,
    is_persisted_activity,
)
from ishiban.history_time import valid_history_time
from ishiban.observation import ProtocolError
from ishiban.read_failure import read_failure_category
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call
from ishiban.storage.projection_evidence import (
    is_present_projection,
    projection_enrichment_fence,
    projection_message_revision,
)
from ishiban.task_ownership import read_permit

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ProbeFailureCategory
    from ishiban.session_registry import ExternalSessionRef
    from ishiban.storage import Store

LOGGER = logging.getLogger(__name__)

type Lookup[T] = cabc.Callable[[str, int], cabc.Awaitable[T | None]]
type ProviderReaders = cabc.Mapping[tuple[str, str], ReadCapabilities]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadCapabilities:
    """Offer independent operations bound to one upstream workspace."""

    activity: Lookup[ObservedSession] | None = None
    agent: Lookup[AgentDetails] | None = None
    recency: Lookup[SessionShowMetadata] | None = None
    background: Lookup[bool] | None = None


class UpstreamSessionMissingError(LookupError):
    """Signal positive confirmation that the owner no longer has the session."""


class ReadStatus(enum.StrEnum):
    """Keep verified absence separate from failures and partial evidence."""

    AVAILABLE = "available"
    EMPTY = "empty"
    MISSING = "missing"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    STALE = "stale"
    PARTIAL = "partial"


@dc.dataclass(frozen=True, slots=True)
class ReadResult[T]:
    """Retain the original watermark even after discarding a late response."""

    status: ReadStatus
    basis: int
    value: T | None = None
    generation: int = 0
    failure_category: ProbeFailureCategory | None = None


def _storage_fault_name(error: StorageUnavailableError) -> str:
    """Identify the database fault without exposing the SQL or its parameters.

    Returns
    -------
    str
        For example, a wrapped SQLite lock failure reports OperationalError.
    """
    return type(error.__cause__ or error).__name__


def _tags(owner: ExternalSessionRef) -> str:
    """Correlate read diagnostics without recording upstream identities.

    Returns
    -------
    str
        For example, two providers with the same session ID have distinct tags.
    """
    return (
        f"provider_tag={identity_tag(owner.provider_instance)} "
        f"workspace_tag={identity_tag(owner.upstream_workspace)} "
        f"session_tag={identity_tag(owner.external_id)}"
    )


def _basis(projection: dict[str, object]) -> int:
    """Extract the execution revision.

    Returns
    -------
    int
        For example, an initial catalogue row has revision zero.
    """
    return int(str(projection.get("lastActivityEventId") or 0))


def _cache_prefix(owner: ExternalSessionRef, generation: int) -> int:
    """Keep first-generation CLI keys compatible while fencing reconnects.

    Returns
    -------
    int
        For example, reconnecting changes the high word even for unchanged sessions.
    """
    if owner.provider_instance == LEGACY_PROVIDER and generation == 1:
        return 0
    return generation << 64


def _cache_revision(row: dict[str, object], *, show: bool) -> int:
    """Give two-argument readers a private cache revision.

    Returns
    -------
    int
        For example, after the first message change, show readers use the
        local event ID so a timestamp returning to its prior value cannot
        revive cached history. Activity ignores message-only refreshes.
    """
    if show and projection_message_revision(row):
        return int(str(row["lastEventId"]))
    return projection_enrichment_fence(row)


def _verified[T](value: T | None, external_id: str) -> T | None:
    """Contain provider failures within the affected member.

    Returns
    -------
    T or None
        For example, discard a response for a different upstream session.
    """
    if isinstance(value, ObservedSession) and not is_persisted_activity(
        value, external_id
    ):
        return None
    if isinstance(value, SessionShowMetadata):
        if value.session_id != external_id:
            return None
        timestamp = value.latest_history_at
        if timestamp is not None and valid_history_time(timestamp) is None:
            return None
    return value


def _evidence(row: dict[str, object], *, show: bool) -> tuple[int, int, int]:
    """Select the revisions that can supersede one response.

    Returns
    -------
    tuple[int, int, int]
        For example, only metadata reads depend on message time changes.
    """
    return (
        _basis(row),
        projection_enrichment_fence(row),
        projection_message_revision(row) if show else 0,
    )


def _classify(value: object) -> ReadStatus:
    """Classify successful responses without dropping partial facts.

    Returns
    -------
    ReadStatus
        For example, an empty history remains a successful recency read.
    """
    if isinstance(value, SessionShowMetadata) and value.latest_history_at is None:
        return ReadStatus.EMPTY
    if isinstance(value, AgentDetails):
        if value.configuration_id and not value.configuration_name:
            return ReadStatus.PARTIAL
        details = (value.agent_type, value.configuration_id, value.configuration_name)
        if not any(details):
            return ReadStatus.EMPTY
    return ReadStatus.AVAILABLE


@dc.dataclass(frozen=True, slots=True)
class SessionReads:
    """Resolve public identities before entering an adapter's cache or process."""

    store: Store
    providers: ProviderReaders
    semaphore: asyncio.Semaphore = dc.field(
        default_factory=lambda: asyncio.Semaphore(4)
    )
    timeout: float = 45.0
    generation: int = 0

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
        basis = _basis(projection)
        try:
            owner = await self.store.registry.owner(session_id)
        except StorageUnavailableError as error:
            LOGGER.warning(
                "operation=session_binding.owner category=storage "
                "error=%.64s workspace_tag=%s session_tag=%s",
                _storage_fault_name(error),
                identity_tag(self.store.workspace_id),
                identity_tag(session_id),
            )
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        if owner is None or projection.get("sessionId") != session_id:
            return ReadResult(ReadStatus.MISSING, basis)
        key = (owner.provider_instance, owner.upstream_workspace)
        readers = self.providers.get(key)
        if readers is None:
            LOGGER.debug(
                "operation=session_read category=provider_unavailable %s", _tags(owner)
            )
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        read = select(readers)
        if read is None:
            LOGGER.debug("operation=session_read category=unsupported %s", _tags(owner))
            return ReadResult(ReadStatus.UNSUPPORTED, basis)
        show = read is readers.recency or read is readers.agent
        try:
            return await self._invoke(read, owner, projection, show=show)
        except StorageUnavailableError as error:
            LOGGER.warning(
                "operation=session_read category=storage error=%.64s %s",
                _storage_fault_name(error),
                _tags(owner),
            )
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
        basis = _basis(projection)
        journal = self.store.journal(
            owner.provider_instance, upstream_workspace=owner.upstream_workspace
        )
        generation = self.generation or await storage_call(journal.current_generation())
        if generation is None:
            LOGGER.debug(
                "operation=session_read category=missing_generation %s", _tags(owner)
            )
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        revision = _cache_prefix(owner, generation) | _cache_revision(
            projection, show=show
        )
        outcome = await self._read(read, owner, revision, basis)
        current = await storage_call(
            self.store.session_projection(str(projection["sessionId"]))
        )
        if await storage_call(journal.current_generation()) != generation:
            LOGGER.debug(
                "operation=session_read category=stale reason=generation %s",
                _tags(owner),
            )
            return ReadResult(ReadStatus.STALE, basis)
        if not is_present_projection(current) or _evidence(
            current, show=show
        ) != _evidence(projection, show=show):
            LOGGER.debug(
                "operation=session_read category=stale reason=evidence %s", _tags(owner)
            )
            return ReadResult(ReadStatus.STALE, basis)
        return dc.replace(outcome, generation=generation)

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
                value = _verified(
                    await read(owner.external_id, revision), owner.external_id
                )
        except UpstreamSessionMissingError:
            return ReadResult(ReadStatus.MISSING, basis)
        except TimeoutError:
            LOGGER.warning(
                "operation=session_read category=deadline timeout=%g %s",
                self.timeout,
                _tags(owner),
            )
            value = None
        except (OSError, ProtocolError, msgspec.DecodeError) as error:
            category = read_failure_category(error)
            LOGGER.warning(
                "operation=session_read category=%s %s", category, _tags(owner)
            )
            return ReadResult(ReadStatus.UNAVAILABLE, basis, failure_category=category)
        if value is None:
            return ReadResult(ReadStatus.UNAVAILABLE, basis)
        return ReadResult(_classify(value), basis, value)

    async def activity(
        self, session_id: str, projection: dict[str, object]
    ) -> ObservedSession | None:
        """Translate a verified external identity before projection.

        Returns
        -------
        ObservedSession or None
            For example, a local observation retains its assigned public UUID.
        """
        return (await self.activity_result(session_id, projection)).value

    async def activity_result(
        self, session_id: str, projection: dict[str, object]
    ) -> ReadResult[ObservedSession]:
        """Carry the captured generation through a lazy sidecar write.

        Returns
        -------
        ReadResult[ObservedSession]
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

    def bind(self, store: Store, legacy: ReadCapabilities) -> SessionReads:
        """Retain the CLI as the sole owner of legacy sessions.

        Returns
        -------
        SessionReads
            For example, an empty configuration routes only legacy reads.
        """
        key = (LEGACY_PROVIDER, store.workspace_id)
        return SessionReads(store, {**self.providers, key: legacy})
