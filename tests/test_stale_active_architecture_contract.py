"""State the owned-reader and pure-policy boundaries of stale reconciliation."""

import asyncio
import logging
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support
from diagnostic_assertions import drain
from stale_active_reader_support import owned_blocked_reconcile
from test_stale_active_reconciler import _seeded_reconciler

from ishiban import lazy_activity, runtime_evidence
from ishiban.domain import ObservedSession, Turn
from ishiban.stale_active_reconciler import StaleActiveOptions, StaleActiveReconciler
from ishiban.storage.enrichment_writer import StoreEnrichment

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.lazy_activity import LazyActivity


def test_reconciler_does_not_create_a_reader_before_worker_start() -> None:
    """Reader construction belongs to a generation lifetime, not the constructor."""
    factory = mock.Mock()
    store = mock.Mock(workspace_id="w1")
    StaleActiveReconciler(store, "leynos", StaleActiveOptions(reader_factory=factory))
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_store_composes_targeted_reconciliation_operations(
    tmp_path: pathlib.Path,
) -> None:
    """The store owns one enrichment collaborator rather than inheriting writes."""
    async with storage_support.opened_store(tmp_path) as store:
        assert isinstance(store.enrichment, StoreEnrichment), (
            "Targeted writes should be composed under the store's existing fence."
        )


def test_pure_targeted_rule_rejects_erasure_and_preserves_metadata() -> None:
    """Targeted evidence policy must be usable without a database or row dict."""
    previous = runtime_evidence.TargetedProjectionEvidence(
        machine_id="m-new",
        title="New title",
        archived=True,
        latest_turn_state="failed",
    )
    observed = ObservedSession(
        session_id="s1",
        machine_id="m-old",
        title="Old title",
        state="idle",
        source="persisted",
        freshness="synced",
    )
    assert runtime_evidence.reconcile_targeted_evidence(previous, observed) is None, (
        "A missing latest turn cannot erase a stored failed outcome."
    )
    completed = msgspec.structs.replace(
        observed, latest_turn=Turn("turn-new", "completed")
    )
    preserved = runtime_evidence.reconcile_targeted_evidence(previous, completed)
    assert preserved is not None, "A complete targeted observation remains eligible."
    assert (preserved.machine_id, preserved.title, preserved.archived) == (
        "m-new",
        "New title",
        True,
    ), "The pure rule must preserve newer committed metadata."


@pytest.mark.asyncio
async def test_ineligible_targeted_read_has_distinct_aggregate_counter(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An ineligible persisted result must not be counted as an unavailable CLI."""
    reader = mock.Mock(
        read_outcome=mock.AsyncMock(return_value=lazy_activity.IneligibleRead()),
        close=mock.AsyncMock(),
    )
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(
            store, reader_factory=lambda: typ.cast("LazyActivity", reader)
        ) as (reconciler, generation, _watermark),
    ):
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            count = await reconciler.reconcile_once(generation)
    assert count == 0, "An ineligible read cannot commit a reconciliation."
    drain()
    summaries = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.stale_active_reconciler"
    ]
    assert len(summaries) == 1, "One sweep emits one aggregate summary."
    assert "ineligible=1" in summaries[0], (
        "Ineligible evidence must be distinct from an unavailable read."
    )
    assert "unavailable=0" in summaries[0], (
        "A valid but ineligible result did not fail the CLI transport."
    )


async def _fail_while_owned(task: asyncio.Task[int], release: asyncio.Event) -> None:
    """Raise inside task ownership to exercise exceptional cleanup.

    Raises
    ------
    RuntimeError
        The simulated readiness failure after entering ownership.
    """
    async with owned_blocked_reconcile(task, release):
        message = "readiness failed"
        raise RuntimeError(message)


@pytest.mark.asyncio
async def test_owned_blocked_reconcile_reaps_on_exception() -> None:
    """An exceptional readiness path cannot leave the task waiting forever."""
    release = asyncio.Event()

    async def blocked() -> int:
        """Wait for the barrier as a stand-in for a targeted read.

        Returns
        -------
        int
            An arbitrary completion value if the barrier is released.
        """
        await release.wait()
        return 0

    task = asyncio.create_task(blocked())
    with pytest.raises(RuntimeError, match="readiness failed"):
        await _fail_while_owned(task, release)
    assert release.is_set(), "The owner must release its barrier on failure."
    assert task.done(), "The owner must reap its task on failure."


@pytest.mark.asyncio
@pytest.mark.parametrize("sessions", [None, {}, "invalid"], ids=["null", "map", "text"])
async def test_malformed_snapshot_sessions_raise_explicit_error(
    sessions: object,
) -> None:
    """A broken store snapshot must surface as an error, not an empty sweep."""
    store = mock.Mock(
        workspace_id="w1", snapshot=mock.AsyncMock(return_value={"sessions": sessions})
    )
    reader = mock.Mock(close=mock.AsyncMock())
    reconciler = StaleActiveReconciler(
        store, "leynos", StaleActiveOptions(reader_factory=lambda: reader)
    )
    with pytest.raises(TypeError, match="sessions"):
        await reconciler.reconcile_once(2)
    reader.close.assert_awaited_once()
