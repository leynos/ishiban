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


def _visible_history(turn_ids: tuple[str, ...]) -> dict[str, object]:
    """Build a bounded visible-history frame for explicit author identities.

    Returns
    -------
    dict[str, object]
        A public Lody response containing only the requested turn IDs.
    """
    return {
        "ok": True,
        "workspaceId": "w1",
        "sessionId": "s1",
        "total": len(turn_ids),
        "returned": len(turn_ids),
        "entries": [
            {
                "index": index,
                "id": f"message-{index}",
                "role": "assistant",
                "text": "Visible prose",
                "author": {"turnId": turn_id},
            }
            for index, turn_id in enumerate(turn_ids)
        ],
    }


@pytest.mark.asyncio
async def test_visible_history_joins_only_exact_retained_turns_in_current_scope(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """An older failed turn remains available after the latest projection moves on."""
    history = _visible_history((
        "assistant:old",
        "assistant:foreign-only",
        "assistant:missing",
    ))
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


def _mock_visible_turn_ids(cmd_mox: CmdMox, turn_ids: tuple[str, ...]) -> None:
    """Supply visible history with the requested explicit author identities."""
    (
        cmd_mox
        .mock("lody")
        .with_args(
            "session", "history", "s1", "--workspace", "w1", "--limit", "250", "--json"
        )
        .returns(stdout=json.dumps(_visible_history(turn_ids)))
    )


async def _selected_history(store: Store) -> dict[str, typ.Any]:
    """Read the current selected session's history through the Falcon route.

    Returns
    -------
    dict[str, typ.Any]
        The validated visible-history response for the selected revision.
    """
    projection = await store.session_projection("s1")
    assert projection is not None, "The selected session must have a projection."
    revision = projection["lastEventId"]
    async with testing.ASGIConductor(create_app(store)) as client:
        response = await client.get(
            f"/api/v1/studio/history?workspaceId=w1&sessionId=s1&revision={revision}"
        )
    assert response.status_code == 200, "The selected history must be readable."
    return response.json


@pytest.mark.asyncio
async def test_history_joins_a_5000_character_retained_turn_id(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """A bounded lookup retains explicit long IDs already stored by the journal."""
    long_id = f"old-{'x' * 4996}"
    _mock_visible_turn_ids(cmd_mox, (long_id,))
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed_turn(
            store, generation, 1, ("s1", Turn(long_id, "failed", error="Old failure"))
        )
        await _seed_turn(store, generation, 2, ("s1", Turn("new", "completed")))

        response = await _selected_history(store)

        evidence = response["turnEvidence"]
        assert list(evidence) == [long_id], (
            "The exact 5000-character historical identity must remain joinable."
        )
        assert evidence[long_id]["state"] == "failed", (
            "The retained failure must decorate the visible long-ID message."
        )


@pytest.mark.asyncio
async def test_history_marks_assistant_id_shared_by_old_and_latest_turns(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """Report ambiguity while keeping an unambiguous latest user ID joinable."""
    shared_id = "assistant:shared"
    _mock_visible_turn_ids(cmd_mox, (shared_id, "latest"))
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed_turn(
            store,
            generation,
            1,
            ("s1", Turn("older", "failed", assistant_turn_id=shared_id)),
        )
        await _seed_turn(
            store,
            generation,
            2,
            ("s1", Turn("latest", "completed", assistant_turn_id=shared_id)),
        )

        response = await _selected_history(store)

        assert shared_id not in response["turnEvidence"], (
            "Two retained rows must not supply an arbitrary shared-ID outcome."
        )
        assert response["undecoratedTurnIds"] == [shared_id], (
            "The browser must suppress public-turn matches for ambiguous IDs."
        )
        assert response["turnEvidence"]["latest"]["state"] == "completed", (
            "The exact latest user ID remains unambiguous."
        )


@pytest.mark.asyncio
async def test_history_suppresses_id_when_bounded_row_read_is_incomplete(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """More matching rows than the read cap cannot decorate a public turn."""
    shared_id = "assistant:reused"
    _mock_visible_turn_ids(cmd_mox, (shared_id,))
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        for sequence in range(1, 4):
            await _seed_turn(
                store,
                generation,
                sequence,
                ("s1", Turn(f"turn-{sequence}", "failed", assistant_turn_id=shared_id)),
            )
        response = await _selected_history(store)

    assert response["turnEvidence"] == {}, "An incomplete lookup cannot claim a match."
    assert response["undecoratedTurnIds"] == [shared_id], (
        "The browser must suppress even current facts for an unresolved ID."
    )


@pytest.mark.asyncio
async def test_turn_evidence_byte_budget_blocks_unchecked_id(tmp_path: Path) -> None:
    """An oversized ID cannot escape the bounded lookup as a public match."""
    oversized_id = "x" * (2 * 1024 * 1024 + 1)
    async with storage_support.opened_store(tmp_path) as store:
        matches, blocked_ids, limit = await store.turn_evidence.read(
            "s1", 0, frozenset({oversized_id})
        )

    assert matches == {}, "The lookup must stop before querying the database."
    assert blocked_ids == [oversized_id], (
        "The browser must not attach unchecked public facts to this ID."
    )
    assert limit == "oversize", "The caller must be able to report the limit."
