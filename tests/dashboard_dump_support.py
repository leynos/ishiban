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
