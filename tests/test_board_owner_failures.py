"""Count failed owner batches without exposing identity labels or partial views."""

import contextlib as ctx
import typing as typ
from unittest import mock

import pytest
from batch_activity_support import seed_unknown_sessions
from board_replay_support import replay_events
from diagnostic_assertions import assert_warning_contract
from falcon import testing
from read_count_assertions import counted_reads
from storage_support import opened_store
from test_source_replay import _snapshot

from ishiban.api import create_app
from ishiban.diagnostics import identity_tag, read_outcome_counts
from ishiban.domain import StorageUnavailableError

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


def _report(surface: str, size: int, caplog: pytest.LogCaptureFixture) -> None:
    """Require one redacted report and no workspace or session labels."""
    warning = (
        "operation=session_binding.owners category=storage_unavailable "
        f"surface={surface} batch_size={size} workspace_tag={identity_tag('w1')}"
    )
    assert_warning_contract(
        caplog,
        [("ishiban.board_api", warning)],
        secrets=("private SQL", "s1", "w1", "other-session"),
    )


def _outage(store: Store) -> ctx.AbstractContextManager[object]:
    """Fail only the owner query while leaving other storage reads available.

    Returns
    -------
    AbstractContextManager
        For example, a subsequent replay can deliver the original pending event.
    """
    return mock.patch.object(
        type(store.registry),
        "owners",
        side_effect=StorageUnavailableError("private SQL"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "surface"),
    [
        ("/api/v1/snapshot", "snapshot"),
        ("/api/v1/sessions/s1", "session"),
        ("/api/v1/session-detail?sessionId=s1", "session"),
        ("/.json", "export"),
    ],
)
async def test_owner_outage_cannot_publish_a_false_board(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, path: str, surface: str
) -> None:
    """Count an unavailable response once on its own surface, never per identity."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1", "other-session"])
        async with testing.ASGIConductor(create_app(store)) as api:
            with _outage(store), counted_reads(f"session_binding.owners.{surface}"):
                response = await api.simulate_get(path)
            assert response.status_code == 503, "Keep the last known board."
            assert "private" not in response.text, "Hide private fault details."
    _report(surface, 1 if surface == "session" else 2, caplog)


@pytest.mark.asyncio
async def test_interrupted_replay_resumes_without_counting_success(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Do not acknowledge the failed batch or count its successful retry twice."""
    async with opened_store(tmp_path) as store:
        cursor = await store.ingest(_snapshot(1), await store.begin_generation())
        resource = replay_events(store)
        with counted_reads("session_binding.owners.events"):
            with _outage(store):
                async with ctx.aclosing(resource.tail(cursor - 1)) as stream:
                    with pytest.raises(StopAsyncIteration):
                        await anext(stream)
            async with ctx.aclosing(resource.tail(cursor - 1)) as stream:
                event = await anext(stream)
            assert event.event_id == str(cursor), "Retry the unacknowledged event."
    _report("events", 1, caplog)


def test_board_failure_labels_are_fixed() -> None:
    """Do not allocate counters by workspace, session, batch size or retry."""
    labels = {
        key
        for key in read_outcome_counts()
        if key.startswith("session_binding.owners.")
    }
    assert labels == {
        f"session_binding.owners.{surface}"
        for surface in ("snapshot", "session", "export", "events")
    }, "Only operation and surface belong in the key."
