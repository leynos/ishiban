"""Exercise opt-in stale-active reader semantics and cache revision isolation."""

from unittest import mock

import msgspec
import pytest

from ishiban.domain import ObservedSession
from ishiban.lazy_activity import LazyActivity
from ishiban.stale_active_read import IneligibleRead, ObservedRead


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


def test_unknown_persisted_reader_is_opt_in() -> None:
    """Ordinary lazy reads reject unknown activity; reconciliation accepts it."""
    ordinary = LazyActivity("w1", "leynos")
    reconciler = LazyActivity.with_unknown_persisted("w1", "leynos")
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
    assert isinstance(ordinary._decode_response(data, "s1"), IneligibleRead), (
        "Ordinary API reads must not promote persisted unknown activity."
    )
    assert reconciler._decode_response(data, "s1") == ObservedRead(
        _unknown_observation()
    ), "Stale-active clearing must accept synced persisted unknown evidence."


@pytest.mark.asyncio
async def test_catalogue_revision_partitions_only_opt_in_cache_reads() -> None:
    """An eligible later catalogue revision must trigger a fresh targeted read."""
    reader = LazyActivity.with_unknown_persisted("w1", "leynos")
    read = mock.AsyncMock(
        side_effect=[
            ObservedRead(_unknown_observation()),
            ObservedRead(_unknown_observation()),
        ]
    )
    try:
        with mock.patch.object(reader, "_observe", read):
            await reader.read("s1", 1, catalogue_revision=2)
            await reader.read("s1", 1, catalogue_revision=2)
            await reader.read("s1", 1, catalogue_revision=3)
            assert read.await_count == 2, (
                "A changed catalogue revision must use a different bounded cache key."
            )
    finally:
        await reader.close()
