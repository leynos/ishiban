"""Exercise opt-in stale-active reader semantics and cache revision isolation."""

import typing as typ

import msgspec
import pytest
import storage_support

from ishiban.domain import ObservedSession
from ishiban.lazy_activity import LazyActivity
from ishiban.stale_active_read import IneligibleRead, ObservedRead

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox


def _unknown_observation() -> ObservedSession:
    """Build persisted unknown evidence suitable only for stale clearing.

    Returns
    -------
    ObservedSession
        A synced persisted result with unknown activity.
    """
    return ObservedSession(
        session_id="s1", state="unknown", source="persisted", freshness="synced"
    )


def _stub_unknown_observe(cmd_mox: CmdMox, *, count: int) -> None:
    """Supply a real CLI boundary response to the selected number of reads."""
    data = msgspec.json.encode({
        "ok": True,
        "version": 1,
        "workspaceId": "w1",
        "session": {
            "sessionId": "s1",
            "state": "unknown",
            "source": "persisted",
            "freshness": "synced",
        },
    })
    cmd_mox.mock("lody").with_args(
        "session", "observe", "--workspace", "leynos", "--json", "--", "s1"
    ).returns(stdout=data.decode()).times(count)


@pytest.mark.asyncio
async def test_unknown_persisted_reader_is_opt_in(cmd_mox: CmdMox) -> None:
    """Ordinary lazy reads reject unknown activity; reconciliation accepts it."""
    _stub_unknown_observe(cmd_mox, count=2)
    ordinary = LazyActivity("w1", "leynos")
    reconciler = LazyActivity.with_unknown_persisted("w1", "leynos")
    try:
        assert isinstance(await ordinary.read_outcome("s1", 1), IneligibleRead), (
            "Ordinary API reads must not promote persisted unknown activity."
        )
        assert await reconciler.read_outcome("s1", 1) == ObservedRead(
            _unknown_observation()
        ), "Stale-active clearing must accept synced persisted unknown evidence."
    finally:
        await ordinary.close()
        await reconciler.close()


@pytest.mark.asyncio
async def test_catalogue_revision_partitions_only_opt_in_cache_reads(
    cmd_mox: CmdMox,
) -> None:
    """An eligible later catalogue revision must trigger a fresh targeted read."""
    _stub_unknown_observe(cmd_mox, count=2)
    reader = LazyActivity.with_unknown_persisted("w1", "leynos")
    try:
        assert await reader.read_outcome("s1", 1, catalogue_revision=2) == (
            ObservedRead(_unknown_observation())
        ), "The first revision read must return the persisted unknown observation."
        assert await reader.read_outcome("s1", 1, catalogue_revision=2) == (
            ObservedRead(_unknown_observation())
        ), "A repeated revision must reuse the same eligible observation."
        assert await reader.read_outcome("s1", 1, catalogue_revision=3) == (
            ObservedRead(_unknown_observation())
        ), "A changed catalogue revision must use a fresh CLI result."
    finally:
        await reader.close()


@pytest.mark.asyncio
async def test_targeted_read_leaves_store_unchanged(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """A real bounded read must not write projections or journal evidence."""
    _stub_unknown_observe(cmd_mox, count=1)
    async with storage_support.opened_store(tmp_path) as store:
        before = storage_support.as_snapshot(await store.snapshot())
        events_before = storage_support.as_events(await store.events(after=0))
        reader = LazyActivity.with_unknown_persisted(store.workspace_id, "leynos")
        try:
            assert await reader.read_outcome("s1", 1) == ObservedRead(
                _unknown_observation()
            ), "A targeted read must return persisted unknown evidence."
        finally:
            await reader.close()
        assert storage_support.as_snapshot(await store.snapshot()) == before, (
            "A targeted read must not change stored projections."
        )
        assert (
            storage_support.as_events(await store.events(after=0)) == events_before
        ), "A targeted read must not append a journal event."
