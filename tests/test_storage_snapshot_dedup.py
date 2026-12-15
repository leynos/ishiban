"""Reconnect snapshots append to the journal only when the session changed."""

import typing as typ

import msgspec
import pytest
import storage_support as support

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.domain import ObservedSession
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

    Skipping the row also skips its `(stream_id, sequence)` replay identity.
    That is safe because the skipped snapshot cannot be replayed to the store:
    `streamId` changes across launches, and the stream-position check rejects a
    repeated sequence within one child process before `decode_event` returns.
    See the observation design document's reconnect-reconciliation section.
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
