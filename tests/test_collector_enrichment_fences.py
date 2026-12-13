"""Exercise guarded enrichment writes across generated evidence transitions."""

import asyncio
import contextlib
import tempfile
from pathlib import Path

import hypothesis as hyp
import msgspec
import test_collector_enrichment_unknown_fence as fence_support
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from storage_support import opened_store

import ishiban.storage.enrichment_writer as writer
from ishiban.runtime_evidence import RecencyUpdate
from ishiban.storage.projection_evidence import (
    projection_activity_watermark,
    projection_enrichment_fence,
    projection_message_revision,
)


class EnrichmentFenceMachine(RuleBasedStateMachine):
    """Keep one captured read basis while stored evidence changes around it."""

    def __init__(self) -> None:
        """Open an isolated real store for this generated transition trace."""
        super().__init__()
        with contextlib.ExitStack() as resources:
            directory = resources.enter_context(
                tempfile.TemporaryDirectory(dir="/var/tmp")
            )
            self.runner = resources.enter_context(asyncio.Runner())
            self.store_context = opened_store(Path(directory))
            self.store = self.runner.run(self.store_context.__aenter__())
            resources.callback(self._close_store)
            self.generation, self.basis = self.runner.run(
                fence_support._seed_child(self.store)
            )
            self.read_generation = self.generation
            self.sequence = 10
            initial = self.runner.run(self.store.session_projection("child"))
            assert initial is not None, "The seeded child projection must exist."
            self.read_fence = projection_enrichment_fence(initial)
            self.read_revision = projection_message_revision(initial)
            self.read_message_at: float | None = None
            self.resources = resources.pop_all()

    def _close_store(self) -> None:
        """Close the asynchronous store while its runner is still active."""
        self.runner.run(self.store_context.__aexit__(None, None, None))

    def teardown(self) -> None:
        """Close the store and its loop before discarding the temp database."""
        try:
            self.resources.close()
        finally:
            super().teardown()

    async def _current(self) -> dict[str, object]:
        """Return the current child projection, which the seed always creates.

        Returns
        -------
        dict[str, object]
            The retained child projection.
        """
        projection = await self.store.session_projection("child")
        assert projection is not None, "The seeded child remains retained."
        return projection

    async def _reject_without_mutation(self, *, activity: bool) -> None:
        """Reject an obsolete writer result without appending or changing storage."""
        before = await self._current()
        cursor = await self.store.current_cursor()
        try:
            if activity:
                old = fence_support._older_activity(self.read_generation, self.basis)
                envelope = msgspec.structs.replace(
                    old.envelope, stream_id=f"stale-{self.sequence}"
                )
                self.sequence += 1
                result = await writer.enrich_unknown_activity(
                    self.store.enrichment,
                    writer.WatermarkObservation(
                        envelope,
                        old.generation,
                        old.expected_activity_event_id,
                        self.read_fence,
                    ),
                )
            else:
                result = await writer.record_session_recency(
                    self.store.enrichment,
                    RecencyUpdate(
                        session_id="child",
                        latest_history_at="2026-11-08T00:00:00Z",
                        expected_activity_event_id=self.basis,
                        generation=self.read_generation,
                        message_at=self.read_message_at,
                        expected_enrichment_fence_id=self.read_fence,
                        expected_message_evidence_revision=self.read_revision,
                        expected_stored_message_time_null=True,
                    ),
                )
        except ValueError:
            assert self.read_generation != self.generation, (
                "Only a superseded generation may raise instead of returning None."
            )
            result = None
        assert result is None, "An obsolete captured read cannot commit."
        assert await self.store.current_cursor() == cursor, (
            "Rejected enrichment cannot append to the journal."
        )
        assert await self._current() == before, (
            "Rejected enrichment cannot modify the projection."
        )

    @rule(message_at=st.one_of(st.none(), st.integers(1, 5000)))
    def catalogue_message_time_change(self, message_at: int | None) -> None:
        """Move message evidence without refreshing the captured show basis."""
        self.runner.run(
            fence_support._set_child_message_at(self.store, self.generation, message_at)
        )

    @rule()
    def unknown_turn_update(self) -> None:
        """Advance a private execution fence while keeping ADR 004's watermark."""
        envelope = msgspec.structs.replace(
            fence_support._unknown_turn(f"turn-{self.sequence}"), sequence=self.sequence
        )
        self.sequence += 1
        self.runner.run(self.store.ingest(envelope, self.generation))

    @rule()
    def execution_change(self) -> None:
        """Replace execution evidence with a confirmed running turn."""
        envelope = fence_support._unknown_turn(f"run-{self.sequence}")
        assert envelope.session is not None, "The generated turn needs a session."
        running = msgspec.structs.replace(envelope.session, state="running")
        envelope = msgspec.structs.replace(
            envelope, sequence=self.sequence, session=running
        )
        self.sequence += 1
        self.runner.run(self.store.ingest(envelope, self.generation))

    @rule()
    def generation_bump(self) -> None:
        """Invalidate reads started under an older collector generation."""
        self.generation = self.runner.run(self.store.begin_generation())

    def _execution_basis_changed(self, current: dict[str, object]) -> bool:
        """Compare one captured read with the current execution evidence.

        Returns
        -------
        bool
            Whether a generation, public watermark or private fence moved.
        """
        if self.read_generation != self.generation:
            return True
        if self.basis != projection_activity_watermark(current):
            return True
        return self.read_fence != projection_enrichment_fence(current)

    @rule()
    def activity_read_result(self) -> None:
        """Reject an old activity read after execution or generation changes."""
        current = self.runner.run(self._current())
        if self._execution_basis_changed(current):
            self.runner.run(self._reject_without_mutation(activity=True))

    @rule()
    def show_read_result(self) -> None:
        """Reject an old recency read after message or execution changes."""
        current = self.runner.run(self._current())
        is_stale = self._execution_basis_changed(current)
        if self.read_revision != projection_message_revision(current):
            is_stale = True
        if current.get("lastMessageAt") != self.read_message_at:
            is_stale = True
        if is_stale:
            self.runner.run(self._reject_without_mutation(activity=False))

    @rule()
    def fresh_show_read_result(self) -> None:
        """Record a current show result only for its exact message evidence."""
        current = self.runner.run(self._current())
        message_at = current.get("lastMessageAt")
        if message_at is not None and not isinstance(message_at, (int, float)):
            return
        basis = projection_activity_watermark(current)
        if basis is None:
            return
        update = RecencyUpdate(
            session_id="child",
            latest_history_at="2026-11-10T00:00:00Z",
            expected_activity_event_id=basis,
            generation=self.generation,
            message_at=message_at,
            expected_enrichment_fence_id=projection_enrichment_fence(current),
            expected_message_evidence_revision=projection_message_revision(current),
            expected_stored_message_time_null=message_at is None,
        )
        committed = self.runner.run(
            writer.record_session_recency(self.store.enrichment, update)
        )
        if committed is not None:
            saved = self.runner.run(self._current())
            assert saved.get("recencyCheckedMessageAt") == message_at, (
                "The committed recency must retain the exact message time."
            )
            assert saved.get("recencyActivityEventId") == basis, (
                "The committed recency must retain the read watermark."
            )
            assert saved.get("recencyChecked") is True, (
                "The current show result must mark recency checked."
            )

    @invariant()
    def public_cursor_remains_bounded_by_journal(self) -> None:
        """Every retained cursor belongs to the append-only source journal."""
        cursor = self.runner.run(self.store.current_cursor())
        events = self.runner.run(self.store.events(0))
        assert cursor >= len(events), "The cursor cannot precede retained events."


TestEnrichmentFences = EnrichmentFenceMachine.TestCase
TestEnrichmentFences.settings = hyp.settings(
    max_examples=12, stateful_step_count=12, deadline=None
)
