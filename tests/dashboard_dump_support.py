"""Seed the observed child used by read-only dashboard endpoint tests."""

import typing as typ

from ishiban.domain import CatalogueEntry, Envelope, ObservedSession

if typ.TYPE_CHECKING:
    from ishiban.storage import Store


async def seed_running_child(store: Store, generation: int) -> None:
    """Commit child metadata and one observed running state in journal order."""
    await store.catalogue(
        CatalogueEntry(
            session_id="child-1",
            parent_session_id="root-1",
            machine_id="m1",
            title="Child tab",
            archived=False,
            repo_full_name="leynos/ishiban",
            branch_name="issue-93-dashboard-json-dump",
            pull_requests=[],
            stage="planning",
            stage_reason="No associated PR",
        ),
        generation,
    )
    await store.ingest(
        Envelope(
            version=1,
            stream_id="s1",
            sequence=1,
            observed_at=1_765_000_000_000,
            workspace_id="ws-1",
            type="session.changed",
            session_id="child-1",
            session=ObservedSession(
                session_id="child-1",
                machine_id="m1",
                title="Child tab",
                archived=False,
                state="running",
                source="persisted",
                freshness="synced",
                latest_turn=None,
                active_turns=[],
            ),
        ),
        generation,
    )


async def seed_cached_archived_activity(
    store: Store,
) -> tuple[dict[str, object], dict[str, tuple[int, str]]]:
    """Cache idle activity for a real archived unknown snapshot session.

    Returns
    -------
    tuple[dict[str, object], dict[str, tuple[int, str]]]
        Durable snapshot and cached row captured before the export request.

    Raises
    ------
    ValueError
        If the archived fixture is not unknown or the cache row is missing.
    """
    snapshot = await store.snapshot()
    sessions = typ.cast("list[dict[str, object]]", snapshot["sessions"])
    archived = next(
        session for session in sessions if session["sessionId"] == "archived-1"
    )
    if archived["state"] != "unknown":
        msg = "The cache fixture must belong to an eligible unknown snapshot session."
        raise ValueError(msg)
    await store._activity_cache.remember({
        "sessionId": "archived-1",
        "lastEventId": archived["lastEventId"],
        "state": "idle",
    })
    cached = await store._activity_cache._read_workspace_cache({"archived-1"})
    if "archived-1" not in cached:
        msg = "The sidecar must contain the eligible snapshot session before export."
        raise ValueError(msg)
    return snapshot, cached
