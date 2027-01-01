"""Commit three collector-owned quiet enrichment operations.

Targeted stale reconciliation, unknown-activity backfill and session recency
share ``StoreEnrichment``'s write lock and transaction. The guards in
``ishiban.storage.projection_evidence`` reject changed execution and message
evidence before a write. ``ishiban.storage.store`` exposes this transaction
owner as ``store.enrichment``.
"""

import contextlib as ctx
import dataclasses as dc
import typing as typ

import msgspec

import ishiban.storage.projection_evidence as stored
from ishiban.runtime_evidence import (
    RecencyUpdate,
    is_stale_active_projection,
    quiet_activity_invalidates_recency,
    reconcile_targeted_evidence,
    resolved_state,
)
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.enrichment_commit import (
    EnrichmentCommitted,
    EnrichmentDeclined,
    EnrichmentDuplicate,
    EnrichmentResult,
    enrichment_refusal,
    finish_enrichment_commit,
)
from ishiban.storage.journal_writer import (
    JournalEvent,
    ValidatedEnvelope,
    activity_event,
    insert_event,
)
from ishiban.storage.projection_writer import load_session_projection
from ishiban.storage.projections import apply_quiet_activity, apply_recency
from ishiban.storage.replay import committed_cursor
from ishiban.storage.serialization import utc_timestamp
from ishiban.storage.stale_reconciliation import (
    Committed,
    ReconcileResult,
    Rejected,
)

_INVALID_TARGETED_ENVELOPE = "Invalid targeted stale-active envelope."

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.domain import Envelope, ObservedSession
    from ishiban.storage.writer import JournalWriter


@dc.dataclass(frozen=True, slots=True)
class WatermarkObservation:
    """One targeted persisted observation guarded by its expected watermark."""

    envelope: Envelope
    generation: int
    expected_activity_event_id: int
    expected_enrichment_fence_id: int | None = None


async def write_stale_reconciliation(
    connection: AsyncConnection,
    writer: JournalWriter,
    observation: WatermarkObservation,
) -> ReconcileResult:
    """Atomically ingest a targeted persisted observation if still stale.

    Returns
    -------
    ReconcileResult
        The new cursor, or the fixed reason the guarded write was declined.

    Raises
    ------
    ValueError
        If the targeted envelope lacks synchronized persisted evidence.
    """
    envelope = observation.envelope
    try:
        observed = _validated_persisted_observation(writer.workspace_id, envelope)
    except ValueError:
        raise ValueError(_INVALID_TARGETED_ENVELOPE) from None
    previous = await load_session_projection(
        connection, writer.workspace_id, observed.session_id
    )
    if previous is None:
        return Rejected("missing")
    previous = stored.at_expected_enrichment_fence(
        previous,
        observation.expected_activity_event_id,
        observation.expected_enrichment_fence_id,
    )
    if previous is None or not is_stale_active_projection(
        stored.projection_evidence(previous), generation=observation.generation
    ):
        return Rejected("not_stale")
    envelope = _preserved_targeted_envelope(envelope, observed, previous)
    if envelope is None:
        return Rejected("refused_preserved_evidence")
    validated = ValidatedEnvelope(envelope, provider_instance=LEGACY_PROVIDER)
    result = await writer.ingest(connection, validated, observation.generation)
    return Committed(result.cursor)


def _validated_persisted_observation(
    workspace_id: str, envelope: Envelope
) -> ObservedSession:
    """Validate the workspace and persisted source for an enrichment envelope.

    Returns
    -------
    ObservedSession
        Verified persisted observation ready for a guarded commit.

    Raises
    ------
    ValueError
        If the workspace differs or the persisted evidence is unsynchronized.
    """
    observed = envelope.session
    if envelope.workspace_id != workspace_id or observed is None:
        raise ValueError
    if observed.source != "persisted" or observed.freshness != "synced":
        raise ValueError
    return observed


def _validated_unknown_observation(
    workspace_id: str, envelope: Envelope
) -> ObservedSession:
    """Require concrete activity after the shared persisted-envelope validation.

    Returns
    -------
    ObservedSession
        Persisted observation with a known activity state.

    Raises
    ------
    ValueError
        If the envelope lacks concrete persisted activity.
    """
    observed = _validated_persisted_observation(workspace_id, envelope)
    if resolved_state(observed) == "unknown":
        raise ValueError
    return observed


def _preserved_targeted_envelope(
    envelope: Envelope, observed: ObservedSession, previous: dict[str, object]
) -> Envelope | None:
    """Keep committed metadata and failure evidence during a targeted write.

    Returns
    -------
    Envelope or None
        A safely reconciled observation, or ``None`` when it would erase a failure.

    """
    preserved = reconcile_targeted_evidence(
        stored.targeted_projection_evidence(previous), observed
    )
    return msgspec.structs.replace(envelope, session=preserved) if preserved else None


async def write_unknown_activity_enrichment(
    connection: AsyncConnection,
    scope: StoreEnrichment,
    observation: WatermarkObservation,
) -> EnrichmentResult:
    """Atomically backfill an unknown session with quiet persisted evidence.

    A live event resolving the session or advancing its execution watermark
    returns an ``EnrichmentDeclined`` outcome without modifying the projection.
    Replaying an already committed stream returns ``EnrichmentDuplicate`` and
    does not append or count as a new commit.

    Returns
    -------
    EnrichmentResult
        Committed cursor, deduplicated cursor, or a fixed decline reason.

    Notes
    -----
    Malformed envelopes raise ``ValueError`` and an uninitialized collector
    row raises ``RuntimeError`` before any projection or journal mutation.
    """
    workspace_id = scope.writer.workspace_id
    envelope = observation.envelope
    observed = _validated_unknown_observation(workspace_id, envelope)
    duplicate = await committed_cursor(
        connection, workspace_id, envelope, scope.provider_instance
    )
    if duplicate is not None:
        return EnrichmentDuplicate(duplicate)
    refusal = await enrichment_refusal(
        connection, scope, observation.generation, observed.session_id
    )
    if refusal is not None:
        return refusal
    previous = stored.at_expected_enrichment_fence(
        await load_session_projection(connection, workspace_id, observed.session_id),
        observation.expected_activity_event_id,
        observation.expected_enrichment_fence_id,
    )
    if previous is None:
        return EnrichmentDeclined("watermark_moved")
    if previous.get("state") != "unknown":
        return EnrichmentDeclined("not_unknown")
    envelope = _preserved_targeted_envelope(envelope, observed, previous)
    if envelope is None:
        return EnrichmentDeclined("refused_preserved_evidence")
    observed = _validated_unknown_observation(workspace_id, envelope)
    projection = apply_quiet_activity(
        previous, observed, observation.generation, envelope.observed_at
    )
    has_new_execution = quiet_activity_invalidates_recency(
        stored.projection_execution_facts(previous),
        stored.projection_execution_facts(projection),
    )
    event_id = await insert_event(
        connection,
        workspace_id,
        activity_event(envelope, observed.session_id, scope.provider_instance),
    )
    projection["lastEventId"] = event_id
    if has_new_execution:
        projection["lastActivityEventId"] = event_id
        projection["recencyChecked"] = False
    cursor = await finish_enrichment_commit(
        connection, workspace_id, projection, save_turns=True
    )
    return EnrichmentCommitted(cursor)


async def write_session_recency(
    connection: AsyncConnection,
    scope: StoreEnrichment,
    update: RecencyUpdate,
) -> EnrichmentResult:
    """Persist confirmed family recency only when unchanged execution matches.

    Returns
    -------
    EnrichmentResult
        Committed cursor, or an ``EnrichmentDeclined`` reason for a no-op,
        moved watermark, changed message evidence, or superseded generation.
    """
    workspace_id = scope.writer.workspace_id
    provider_instance = scope.provider_instance
    refusal = await enrichment_refusal(
        connection, scope, update.generation, update.session_id
    )
    if refusal is not None:
        return refusal
    previous = stored.at_expected_enrichment_fence(
        await load_session_projection(connection, workspace_id, update.session_id),
        update.expected_activity_event_id,
        update.expected_enrichment_fence_id,
    )
    if previous is None:
        return EnrichmentDeclined("watermark_moved")
    if not stored.recency_message_basis_matches(previous, update):
        return EnrichmentDeclined("message_basis_moved")
    if not stored.recency_message_revision_matches(previous, update):
        return EnrichmentDeclined("message_revision_moved")
    projection = apply_recency(
        previous,
        latest_history_at=update.latest_history_at,
        activity_event_id=update.expected_activity_event_id,
        message_at=update.message_at,
    )
    if projection == previous:
        return EnrichmentDeclined("unchanged")

    event_id = await insert_event(
        connection,
        workspace_id,
        JournalEvent(
            source="lody.enrich"
            if provider_instance == LEGACY_PROVIDER
            else "session.enrich",
            provider_instance=provider_instance,
            event_type="recency.enriched",
            session_id=update.session_id,
            payload={
                "latestHistoryAt": update.latest_history_at,
                "recencyActivityEventId": update.expected_activity_event_id,
                "recencyCheckedMessageAt": update.message_at,
            },
            received_at=utc_timestamp(),
        ),
    )
    projection["lastEventId"] = event_id
    cursor = await finish_enrichment_commit(connection, workspace_id, projection)
    return EnrichmentCommitted(cursor)


@dc.dataclass(frozen=True, slots=True)
class StoreEnrichment:
    """Bundle store transaction primitives for quiet enrichment commits."""

    engine: AsyncEngine
    write_lock: asyncio.Lock
    writer: JournalWriter
    require_initialized: cabc.Callable[[], None]
    provider_instance: str = LEGACY_PROVIDER

    @ctx.asynccontextmanager
    async def transaction(self) -> cabc.AsyncIterator[AsyncConnection]:
        """Yield one initialized write transaction under the store's shared lock.

        Yields
        ------
        AsyncConnection
            Connection scoped to one guarded enrichment commit.
        """
        self.require_initialized()
        async with self.write_lock, self.engine.begin() as connection:
            yield connection


async def reconcile_stale_observation(
    store_enrichment: StoreEnrichment,
    observation: WatermarkObservation,
) -> ReconcileResult:
    """Atomically commit a targeted persisted observation if still stale.

    Returns
    -------
    ReconcileResult
        The new cursor, or the fixed reason the guarded write was declined.
    """
    async with store_enrichment.transaction() as connection:
        return await write_stale_reconciliation(
            connection, store_enrichment.writer, observation
        )


async def enrich_unknown_activity(
    store_enrichment: StoreEnrichment,
    observation: WatermarkObservation,
) -> EnrichmentResult:
    """Backfill an unknown session quietly while its watermark is unchanged.

    Returns
    -------
    EnrichmentResult
        Committed cursor, deduplicated cursor, or a fixed decline reason.
    """
    async with store_enrichment.transaction() as connection:
        return await write_unknown_activity_enrichment(
            connection,
            store_enrichment,
            observation,
        )


async def record_session_recency(
    store_enrichment: StoreEnrichment,
    update: RecencyUpdate,
) -> EnrichmentResult:
    """Persist confirmed family recency quietly when the watermark matches.

    Returns
    -------
    EnrichmentResult
        Committed cursor, or a fixed decline reason.
    """
    async with store_enrichment.transaction() as connection:
        return await write_session_recency(
            connection,
            store_enrichment,
            update,
        )
