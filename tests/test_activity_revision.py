"""Execution watermarks distinguish current evidence from stale cache rows."""

import typing as typ

import pytest
from storage_support import (
    EventOptions,
    as_snapshot,
    envelope,
    observed_session,
    opened_store,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_execution_evidence_advances_watermark(tmp_path: Path) -> None:
    """Persisted known state and turn transitions advance the watermark.

    For example, a persisted ``running`` observation is superseded by the
    cursor for a later ``turn.started`` transition.
    """
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        observation_cursor = await store.ingest(
            envelope(
                1,
                options=EventOptions(
                    session=observed_session(state="running"),
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert session.get("lastActivityEventId") == observation_cursor, (
            "A persisted known-state observation establishes the execution watermark."
        )

        turn_cursor = await store.ingest(
            envelope(
                2,
                options=EventOptions(
                    event_type="turn.started",
                    user_turn_id="u1",
                    assistant_turn_id="a1",
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert session.get("lastActivityEventId") == turn_cursor, (
            "A turn transition advances the watermark to its journal cursor."
        )
        assert session["latestTurn"] == {
            "userTurnId": "u1",
            "state": "running",
            "assistantTurnId": "a1",
        }, "The watermark advances with the corresponding turn projection."


@pytest.mark.asyncio
async def test_non_evidence_updates_preserve_activity_watermark(
    tmp_path: Path,
) -> None:
    """Metadata, unknown state, and generation changes preserve the watermark."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        evidence_cursor = await store.ingest(
            envelope(
                1,
                options=EventOptions(session=observed_session(state="running")),
            ),
            generation,
        )

        await store.ingest(
            envelope(
                2,
                options=EventOptions(
                    session=observed_session(state="unknown", source="metadata"),
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert session.get("lastActivityEventId") == evidence_cursor, (
            "Metadata refreshes preserve the latest execution evidence cursor."
        )

        await store.ingest(
            envelope(
                3,
                options=EventOptions(
                    session=observed_session(state="unknown", source="persisted"),
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert session.get("lastActivityEventId") == evidence_cursor, (
            "Unknown persisted observations cannot invalidate prior execution evidence."
        )

        next_generation = await store.begin_generation()
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert next_generation == generation + 1, (
            "A collector restart advances its generation."
        )
        assert session.get("lastActivityEventId") == evidence_cursor, (
            "Collector generation changes preserve the execution watermark."
        )


@pytest.mark.asyncio
async def test_removal_with_attached_persisted_session_advances_watermark(
    tmp_path: Path,
) -> None:
    """A removal carrying known persisted evidence advances the watermark.

    The removal keeps the retained projection, but its attached persisted
    ``running`` session is still explicit execution evidence.
    """
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        cursor = await store.ingest(
            envelope(
                1,
                options=EventOptions(
                    event_type="session.removed",
                    session=observed_session(state="running"),
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]

    assert session.get("removed") is True, (
        "A removal event must tombstone its session projection."
    )
    assert session.get("lastActivityEventId") == cursor, (
        "Attached persisted known evidence advances the watermark on removal."
    )


@pytest.mark.asyncio
async def test_turn_identity_branch_precedes_attached_session_evidence(
    tmp_path: Path,
) -> None:
    """A turn event selects its identity branch before the session branch.

    The attached persisted ``waiting`` session would also qualify as evidence,
    yet the turn branch alone decides the watermark and turn events cannot
    merge that attached session state into the projection.
    """
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(
            envelope(
                1,
                options=EventOptions(
                    session=observed_session(state="idle"),
                ),
            ),
            generation,
        )
        turn_cursor = await store.ingest(
            envelope(
                2,
                options=EventOptions(
                    event_type="turn.started",
                    session=observed_session(state="waiting"),
                    user_turn_id="u1",
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]

    assert session.get("lastActivityEventId") == turn_cursor, (
        "A turn transition owns the watermark through its identity branch."
    )
    assert session["state"] == "idle", (
        "A turn event cannot merge its attached session runtime state."
    )
    assert session["latestTurn"] == {"userTurnId": "u1", "state": "running"}, (
        "The turn branch selects the named transition, not the session payload."
    )


@pytest.mark.asyncio
async def test_metadata_running_observation_preserves_watermark(tmp_path: Path) -> None:
    """Source decides evidence; a metadata running state cannot advance it."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        evidence_cursor = await store.ingest(
            envelope(
                1,
                options=EventOptions(session=observed_session(state="idle")),
            ),
            generation,
        )
        await store.ingest(
            envelope(
                2,
                options=EventOptions(
                    session=observed_session(state="running", source="metadata"),
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]

    assert session.get("lastActivityEventId") == evidence_cursor, (
        "Only persisted source evidence can advance the execution watermark."
    )
    assert session["state"] == "idle", (
        "Metadata cannot replace the retained runtime state."
    )


@pytest.mark.asyncio
async def test_duplicate_identity_with_different_payload_preserves_projection(
    tmp_path: Path,
) -> None:
    """A repeated stream identity returns before writing any new projection."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        evidence_cursor = await store.ingest(
            envelope(
                1,
                options=EventOptions(session=observed_session(state="running")),
            ),
            generation,
        )
        before = as_snapshot(await store.snapshot())
        duplicate_cursor = await store.ingest(
            envelope(
                1,
                options=EventOptions(session=observed_session(state="idle")),
            ),
            generation,
        )
        after = as_snapshot(await store.snapshot())
        raw_events = await store.events(after=0)

    assert duplicate_cursor == evidence_cursor, (
        "A duplicate identity returns its original durable cursor."
    )
    assert after["cursor"] == before["cursor"], (
        "A duplicate event cannot advance the workspace cursor."
    )
    assert after["sessions"] == before["sessions"], (
        "A duplicate payload cannot change the stored projection or watermark."
    )
    assert [event["source"] for event in raw_events].count("lody.observe") == 1, (
        "A duplicate event cannot append another journal row."
    )


@pytest.mark.asyncio
async def test_non_evidence_session_starts_without_watermark(tmp_path: Path) -> None:
    """Metadata-only and unknown sessions do not claim execution evidence."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(
            envelope(
                1,
                options=EventOptions(
                    session=observed_session(state="idle", source="metadata"),
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert session.get("lastActivityEventId", 0) == 0, (
            "Metadata-only discovery does not claim execution evidence."
        )

        await store.ingest(
            envelope(
                2,
                options=EventOptions(
                    session=observed_session(state="unknown", source="persisted"),
                ),
            ),
            generation,
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert session.get("lastActivityEventId", 0) == 0, (
            "An unknown persisted state does not claim execution evidence."
        )
