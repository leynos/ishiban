"""Reconnect snapshots append to the journal only when the session changed."""

import typing as typ

import msgspec
import pytest
import storage_support as support
from hypothesis import given
from hypothesis import strategies as st

from ishiban.storage.session_events import unchanged_snapshot_cursor

if typ.TYPE_CHECKING:
    from ishiban.storage.projections import SessionProjection

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.domain import Envelope, ObservedSession
    from ishiban.storage import Store


async def _snapshot_twice(
    store: Store, first: ObservedSession, second: ObservedSession, event_type: str
) -> tuple[int, int, int]:
    """Ingest ``first`` and then ``second`` from two observer generations.

    Returns
    -------
    tuple of int
        The two returned cursors and the number of journalled observations.
    """
    cursors = []
    for generation, session in enumerate((first, second), start=1):
        await store.begin_generation()
        options = support.EventOptions(
            stream_id=f"stream-{generation}", event_type=event_type, session=session
        )
        cursors.append(
            await store.ingest(support.envelope(1, options=options), generation)
        )
    events = support.as_events(await store.events(after=0))
    observations = [event for event in events if event["source"] == "lody.observe"]
    return cursors[0], cursors[1], len(observations)


@pytest.mark.asyncio
async def test_an_unchanged_metadata_snapshot_appends_nothing(tmp_path: Path) -> None:
    """A reconnect that re-sends the same session keeps the journal still.

    The skip records a `skipped_stream_events` receipt instead of a journal
    row, so a retry of the same decoded event still returns this cursor. See
    the observation design document's reconnect-reconciliation section.
    """
    session = support.observed_session(state="unknown", source="metadata")
    async with support.opened_store(tmp_path) as store:
        first, second, journalled = await _snapshot_twice(
            store, session, session, "snapshot"
        )
        snapshot = support.as_snapshot(await store.snapshot())

    assert second == first, "The repeat reports the session's existing cursor."
    assert journalled == 1, "Only the first snapshot reaches the journal."
    session_row = snapshot["sessions"][0]
    assert session_row["lastEventId"] == first, "The session's cursor stays put."
    assert session_row["lastMetadataGeneration"] == 1, (
        "The skipped refresh leaves the stored projection untouched."
    )


@pytest.mark.parametrize(
    ("change", "event_type"),
    [
        ({"title": "Renamed"}, "snapshot"),
        ({"archived": True}, "snapshot"),
        ({}, "session.changed"),
    ],
    ids=["title", "archived", "session-changed"],
)
@pytest.mark.asyncio
async def test_changes_and_session_events_are_still_journalled(
    tmp_path: Path, change: dict[str, object], event_type: str
) -> None:
    """A changed field, or any explicit change event, appends a new row."""
    session = support.observed_session(state="unknown", source="metadata")
    async with support.opened_store(tmp_path) as store:
        first, second, journalled = await _snapshot_twice(
            store, session, msgspec.structs.replace(session, **change), event_type
        )

    assert second > first, "A change receives its own cursor."
    assert journalled == 2, "Both observations are journalled."


@pytest.mark.asyncio
async def test_persisted_evidence_is_always_journalled(tmp_path: Path) -> None:
    """Persisted state re-marks its evidence generation, so it is not a repeat."""
    session = support.observed_session(state="idle")
    async with support.opened_store(tmp_path) as store:
        first, second, journalled = await _snapshot_twice(
            store, session, session, "snapshot"
        )

    assert second > first, "Fresh evidence advances the cursor."
    assert journalled == 2, "Fresh evidence keeps its provenance row."


@pytest.mark.asyncio
async def test_a_retried_skipped_snapshot_keeps_the_newer_projection(
    tmp_path: Path,
) -> None:
    """A retried skip returns its receipt, not the stale snapshot.

    ``ingest_with_retry`` re-submits the same decoded event after an uncertain
    acknowledgement. Without a receipt, the retry re-evaluates the snapshot
    against a projection that a refresh has since updated, finds a difference,
    and restores the older title. The receipt returns the original cursor, so
    the retry changes nothing.
    """
    session = support.observed_session(state="unknown", source="metadata")
    renamed = msgspec.structs.replace(session, title="Renamed")

    def make_snapshot(
        stream: str, sequence: int, observed: ObservedSession
    ) -> Envelope:
        """Build a snapshot envelope on one stream.

        Returns
        -------
        Envelope
            The version-one envelope for ``stream`` and ``sequence``.
        """
        return support.envelope(
            sequence,
            options=support.EventOptions(
                stream_id=stream, event_type="snapshot", session=observed
            ),
        )

    async with support.opened_store(tmp_path) as store:
        await store.begin_generation()
        first = await store.ingest(make_snapshot("stream-1", 1, session), generation=1)
        # A later generation re-sends the same snapshot: it changes nothing, so
        # it is skipped and leaves no journal row of its own.
        await store.begin_generation()
        skipped = make_snapshot("stream-2", 1, session)
        skipped_cursor = await store.ingest(skipped, generation=2)
        # A refresh publishes a newer title, then the skip is retried.
        await store.ingest(make_snapshot("stream-2", 2, renamed), generation=2)
        retried = await store.ingest(skipped, generation=2)
        snapshot = support.as_snapshot(await store.snapshot())

    assert skipped_cursor == first, "The unchanged snapshot is skipped."
    assert retried == skipped_cursor, "A retried skip returns its receipt cursor."
    assert snapshot["sessions"][0]["title"] == "Renamed", (
        "The retry must not restore the stale projection title."
    )


_SNAPSHOT_VALUES = st.tuples(
    st.text(max_size=20),
    st.booleans(),
    st.integers(min_value=1, max_value=10),
    st.integers(min_value=1, max_value=10),
    st.integers(min_value=1, max_value=10**6),
)


@given(values=_SNAPSHOT_VALUES)
def test_the_skip_holds_exactly_when_only_the_metadata_generation_moves(
    values: tuple[str, bool, int, int, int],
) -> None:
    """``unchanged_snapshot_cursor`` skips if and only if nothing but metadata moved.

    The rule must hold for any field values and any generation pair, not just
    the worked example: a changed title, archive flag or cursor must force a
    journal row, and re-marking only ``lastMetadataGeneration`` must not.
    """
    title, archived, metadata, next_metadata, cursor = values
    before: SessionProjection = {
        "title": title,
        "archived": archived,
        "lastMetadataGeneration": metadata,
        "lastEventId": cursor,
    }
    only_metadata: SessionProjection = {
        **before,
        "lastMetadataGeneration": next_metadata,
    }
    assert unchanged_snapshot_cursor(before, only_metadata) == cursor, (
        "A metadata-only re-mark keeps the existing cursor."
    )
    for key, value in (
        ("title", title + "x"),
        ("archived", not archived),
        ("lastEventId", cursor + 1),
    ):
        changed: SessionProjection = {**only_metadata, key: value}
        assert unchanged_snapshot_cursor(before, changed) is None, (
            f"A changed {key} must be journalled."
        )
