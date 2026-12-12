"""Link selected visible history to retained turn rows without changing the journal."""

import json
import typing as typ

import pytest
import storage_support
from falcon import testing

from ishiban.api import create_app
from ishiban.domain import Envelope, ObservedSession, Turn

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox

    from ishiban.storage import Store


EXPECTED_OLD_TURN_EVIDENCE = {
    "assistant:old": {
        "userTurnId": "old",
        "assistantTurnId": "assistant:old",
        "state": "failed",
        "durationMs": 1250,
        "error": "Previous failure",
    }
}


async def _seed_turn(
    store: Store, generation: int, sequence: int, seed: tuple[str, Turn]
) -> None:
    """Commit one visible turn while retaining earlier rows for the session."""
    session_id, turn = seed
    await store.ingest(
        Envelope(
            1,
            "historical-turns",
            sequence,
            1_700_000_000_000 + sequence,
            store.workspace_id,
            "session.changed",
            session_id,
            ObservedSession(
                session_id=session_id,
                machine_id="m1",
                title="Retained history",
                state="idle",
                source="persisted",
                freshness="synced",
                latest_turn=turn,
            ),
        ),
        generation,
    )


async def _seed_retained_turns(store: Store) -> int:
    """Keep an old failed turn and foreign lookalikes before reading history.

    Returns
    -------
    int
        The selected session's current journal revision.
    """
    generation = await store.begin_generation()
    seeds = (
        (
            "s1",
            Turn(
                "old",
                "failed",
                assistant_turn_id="assistant:old",
                duration_ms=1250,
                error="Previous failure",
            ),
        ),
        ("s1", Turn("new", "completed")),
        ("other", Turn("foreign", "running", assistant_turn_id="assistant:old")),
        (
            "other",
            Turn("foreign-only", "running", assistant_turn_id="assistant:foreign-only"),
        ),
    )
    for sequence, seed in enumerate(seeds, start=1):
        await _seed_turn(store, generation, sequence, seed)
    projection = await store.session_projection("s1")
    assert projection is not None, "The selected session must have a revision."
    revision = projection.get("lastEventId")
    assert isinstance(revision, int), "The selected revision must be an integer cursor."
    assert not isinstance(revision, bool), "A boolean cannot be a journal cursor."
    return revision


@pytest.mark.asyncio
async def test_visible_history_joins_only_exact_retained_turns_in_current_scope(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """An older failed turn remains available after the latest projection moves on."""
    history = {
        "ok": True,
        "workspaceId": "w1",
        "sessionId": "s1",
        "total": 3,
        "returned": 3,
        "entries": [
            {
                "index": index,
                "id": f"message-{index}",
                "role": "assistant",
                "text": "Visible prose",
                "author": {"turnId": turn_id},
            }
            for index, turn_id in enumerate((
                "assistant:old",
                "assistant:foreign-only",
                "assistant:missing",
            ))
        ],
    }
    lody = (
        cmd_mox
        .mock("lody")
        .with_args(
            "session", "history", "s1", "--workspace", "w1", "--limit", "250", "--json"
        )
        .returns(stdout=json.dumps(history))
    )
    async with storage_support.opened_store(tmp_path) as store:
        revision = await _seed_retained_turns(store)
        before = storage_support.as_snapshot(await store.snapshot())
        async with testing.ASGIConductor(create_app(store)) as client:
            url = (
                "/api/v1/studio/history?workspaceId=w1&sessionId=s1"
                f"&revision={revision}"
            )
            response = await client.get(url)
            assert response.status_code == 200, "The selected history remains readable."
            assert response.json["turnEvidence"] == EXPECTED_OLD_TURN_EVIDENCE, (
                "Only the exact retained turn from this session may decorate history."
            )
            stale = await client.get(url.replace(f"revision={revision}", "revision=1"))
            assert stale.status_code == 409, (
                "A stale board revision cannot read retained evidence."
            )
            assert lody.call_count == 1, "The rejected revision must not spawn Lody."
            assert storage_support.as_snapshot(await store.snapshot()) == before, (
                "History and retained-turn reads must leave the journal unchanged."
            )
