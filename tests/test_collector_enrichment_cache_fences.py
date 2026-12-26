"""Long-lived collector readers must not replay results across private fences."""

import asyncio
import contextlib as ctx
import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
import test_collector_enrichment_unknown_fence as fence_support
from enrichment_boundary_support import sweep_both
from quiet_poll_support import enrich_unknown
from storage_support import opened_store

from ishiban.activity_enrichment import CollectorEnricher
from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import ObservedSession, Turn
from ishiban.enrichment_readers import (
    InjectedReaderPorts,
    OwnedReaderPorts,
    create_owned_readers,
)
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.public_projection import public_session
from ishiban.session_show import (
    SessionShowMetadata,
    SessionShowReader,
    ShowReadEvidence,
)
from ishiban.stale_active_read import ObservedRead, UnavailableRead
from ishiban.storage.projection_evidence import (
    projection_enrichment_fence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban import lazy_activity, storage


def _family_catalogue(message_at: int | None = None) -> list[RawSession]:
    """Describe the seeded family with the child's current message time.

    Returns
    -------
    list[RawSession]
        Root and child rows for one collector sweep.
    """
    return [
        RawSession(id="root"),
        RawSession(id="child", parent_session_id="root", last_message_at=message_at),
    ]


@dc.dataclass(slots=True)
class _SequentialReads:
    """Control the first activity read and distinguish subsequent Lody results."""

    activity_calls: int = 0
    show_calls: int = 0
    activity_started: asyncio.Event = dc.field(default_factory=asyncio.Event)
    release_activity: asyncio.Event = dc.field(default_factory=asyncio.Event)

    async def observe(self, session_id: str) -> ObservedRead | UnavailableRead:
        """Return old then fresh activity, holding the first child observation.

        Returns
        -------
        ObservedRead or UnavailableRead
            A distinguishable child turn, or an unavailable root read.
        """
        await asyncio.sleep(0)
        if session_id != "child":
            return UnavailableRead()
        self.activity_calls += 1
        if self.activity_calls == 1:
            self.activity_started.set()
            await self.release_activity.wait()
        turn_id = "older-turn" if self.activity_calls == 1 else "fresh-turn"
        return ObservedRead(
            ObservedSession(
                session_id="child",
                state="idle",
                source="persisted",
                freshness="synced",
                latest_turn=Turn(turn_id, "completed"),
            )
        )

    async def show(self, session_id: str) -> SessionShowMetadata:
        """Return old then fresh history for the child show cache.

        Returns
        -------
        SessionShowMetadata
            A timestamp that identifies which child read was used.
        """
        await asyncio.sleep(0)
        if session_id == "child":
            self.show_calls += 1
        history = (
            "2026-11-08T00:00:00Z" if self.show_calls <= 1 else "2026-11-09T00:00:00Z"
        )
        return SessionShowMetadata(
            session_id=session_id,
            agent_type="codex",
            agent_config_id="cfg",
            latest_history_at=history,
        )


@dc.dataclass(slots=True)
class _CollectorCase:
    """Bundle the seeded collector and generation-owned Lody readers."""

    store: storage.Store
    generation: int
    basis: int
    enricher: CollectorEnricher
    readers: OwnedReaderPorts
    activity_reader: lazy_activity.LazyActivity
    show_reader: SessionShowReader
    reads: _SequentialReads


@ctx.asynccontextmanager
async def _opened_case(tmp_path: Path) -> cabc.AsyncIterator[_CollectorCase]:
    """Own the fixture store, Lody reader patches and reader cleanup.

    Yields
    ------
    _CollectorCase
        A seeded family with one persistent reader pair.
    """
    async with opened_store(tmp_path) as store:
        generation, basis = await fence_support._seed_child(store)
        collector = Collector.primary(
            store, "leynos", options=CollectorOptions(github=False)
        )
        activity_reader, show_reader = create_owned_readers(
            store.workspace_id,
            "leynos",
            "lody",
            semaphore=collector.lody_semaphore,
        )
        enricher = CollectorEnricher(
            store,
            "leynos",
            semaphore=collector.lody_semaphore,
        )
        readers = OwnedReaderPorts((activity_reader, show_reader))
        enricher.replace_catalogue(_family_catalogue())
        reads = _SequentialReads()
        with (
            mock.patch.object(activity_reader, "_observe", side_effect=reads.observe),
            mock.patch.object(show_reader, "_read_session", side_effect=reads.show),
        ):
            try:
                yield _CollectorCase(
                    store=store,
                    generation=generation,
                    basis=basis,
                    enricher=enricher,
                    readers=readers,
                    activity_reader=activity_reader,
                    show_reader=show_reader,
                    reads=reads,
                )
            finally:
                await activity_reader.close()
                await show_reader.close()


async def _prime_show_cache(
    store: storage.Store, show_reader: SessionShowReader, basis: int
) -> None:
    """Populate the owned show cache against the original private evidence."""
    original = await store.session_projection("child")
    assert original is not None, "The seeded child must have a projection."
    await show_reader.read(
        "child",
        basis,
        evidence=ShowReadEvidence(
            message_at=None,
            enrichment_fence=projection_enrichment_fence(original),
            message_revision=projection_message_revision(original),
        ),
    )


@pytest.mark.asyncio
async def test_generation_readers_refetch_activity_and_show_after_unknown_turn(
    tmp_path: Path,
) -> None:
    """The next sweep must bypass both pre-fence cached Lody results."""
    async with _opened_case(tmp_path) as case:
        await _prime_show_cache(case.store, case.show_reader, case.basis)
        await case.enricher.enrich_once(case.generation, readers=case.readers)
        first_poll = asyncio.create_task(
            enrich_unknown(case.enricher, case.generation, readers=case.readers)
        )
        try:
            await case.reads.activity_started.wait()
            await case.store.ingest(
                fence_support._unknown_turn("newer-turn"), case.generation
            )
        finally:
            case.reads.release_activity.set()
            await first_poll
        before = await case.store.session_projection("child")
        assert before is not None, "The unknown turn must remain present."
        assert before.get("lastActivityEventId", 0) == case.basis, (
            "The rejected read must leave the public watermark unchanged."
        )
        assert case.reads.show_calls == 1, (
            "The first sweep must reuse the old show result."
        )
        await sweep_both(case.enricher, case.generation, readers=case.readers)

        child = await case.store.session_projection("child")
        assert child is not None, "The child must survive both sweeps."
        assert case.reads.activity_calls == 2, (
            "A changed private fence needs a new observe read."
        )
        assert case.reads.show_calls == 2, (
            "A changed private fence needs a new show read."
        )
        assert child["latestTurn"] == {
            "userTurnId": "fresh-turn",
            "state": "completed",
        }, "A pre-fence cached turn must not replace the changed execution."
        assert child["latestHistoryAt"] == "2026-11-09T00:00:00Z", (
            "A pre-fence cached show must not confirm obsolete recency."
        )


@pytest.mark.asyncio
async def test_null_message_time_aba_refetches_show_without_intermediate_sweep(
    tmp_path: Path,
) -> None:
    """A null-to-time-to-null catalogue change cannot revive cached history."""
    async with _opened_case(tmp_path) as case:
        unavailable = mock.AsyncMock(return_value=None)

        async def show_port(
            session_id: str, basis: int, evidence: ShowReadEvidence
        ) -> SessionShowMetadata | None:
            """Delegate injected show evidence to the owned cache reader.

            Returns
            -------
            SessionShowMetadata or None
                Verified metadata from the seeded show cache.
            """
            return await case.show_reader.read(session_id, basis, evidence=evidence)

        readers = InjectedReaderPorts(unavailable, show_port)
        await case.enricher.enrich_once(
            case.generation,
            readers=readers,
        )
        await fence_support._set_child_message_at(case.store, case.generation, 2_000)
        await fence_support._set_child_message_at(case.store, case.generation, None)
        case.enricher.replace_catalogue(_family_catalogue())
        before = await case.store.session_projection("child")
        assert before is not None, "The child must remain present."
        assert before["recencyChecked"] is False, (
            "The transient message time must invalidate the old check."
        )
        await case.enricher.enrich_once(
            case.generation,
            readers=readers,
        )

        child = await case.store.session_projection("child")
        assert child is not None, "The family child must remain present."
        assert case.reads.show_calls == 2, (
            "An ABA message-time change needs a new show read."
        )
        assert child["latestHistoryAt"] == "2026-11-09T00:00:00Z", (
            "The initial null-keyed history must not be confirmed after the ABA."
        )
        assert "_messageEvidenceRevision" not in public_session(child), (
            "The message revision must stay outside the public projection."
        )
