"""Check exact aggregate counters for each stale-active poll outcome.

The counters also show that a catalogue change during a read refuses its commit.
"""

import asyncio
import logging
import re
import typing as typ
from unittest import mock

import pytest
import storage_support
from quiet_poll_support import reconcile_all
from stale_active_reader_support import (
    _SeededReconcilerSetup,
    _SeededSession,
    idle_observation,
    seed_stale_sessions,
    stub_reader_factory,
    sweep_summaries,
)
from test_stale_active_reconciler import _seeded_reconciler

from ishiban.domain import ObservedSession, Turn
from ishiban.stale_active_reconciler import (
    StaleActiveOptions,
    StaleActiveReconciler,
)
from ishiban.storage.stale_reconciliation import Rejected

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.storage.enrichment_writer import WatermarkObservation


_SESSIONS = [f"s-{index}" for index in range(3)]
_CHANGES: dict[str, cabc.Callable[[StaleActiveReconciler], None]] = {
    "published": lambda active: active.note_catalogue(frozenset(_SESSIONS)),
    "invalidated": lambda active: active.invalidate_catalogue(),
    "touched": lambda active: active.invalidate_sessions(frozenset({_SESSIONS[-1]})),
}


def _expected_summary(**overrides: str) -> dict[str, str]:
    """Return the exact fixed-field map for one sweep summary.

    Returns
    -------
    dict[str, str]
        Every summary field except the elapsed timing, with overrides applied.
    """
    fields = {
        "operation": "stale_active_reconcile",
        "candidates": "1",
        "committed": "0",
        "unavailable": "0",
        "ineligible": "0",
        "not_synced": "0",
        "catalogue_changed": "0",
        "rejected": "0",
        "missing": "0",
        "not_stale": "0",
        "refused_preserved_evidence": "0",
        "aborted": "False",
    }
    fields.update(overrides)
    return fields


def _summary_fields(summary: str) -> dict[str, str]:
    """Parse one summary into exact key/value fields, checking elapsed time.

    Returns
    -------
    dict[str, str]
        Every fixed field, excluding the validated ``elapsed_ms`` field.
    """
    fields = dict(part.split("=", 1) for part in summary.split() if "=" in part)
    elapsed = fields.pop("elapsed_ms")
    assert re.fullmatch(r"\d+", elapsed), "Elapsed time must be a bounded integer."
    return fields


def _assert_summary(caplog: pytest.LogCaptureFixture, **overrides: str) -> None:
    """Assert the single sweep summary carries exactly the expected fields."""
    summaries = sweep_summaries(caplog)
    assert len(summaries) == 1, "One completed sweep produces one summary."
    assert _summary_fields(summaries[0]) == _expected_summary(**overrides), (
        "The summary must report the exact expected outcome counts."
    )


@pytest.mark.asyncio
async def test_sweep_summary_counts_one_committed_observation(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A successful commit increments only the committed counter."""
    observed = mock.AsyncMock(return_value=idle_observation())
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(observed)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            count = await reconcile_all(reconciler, generation)
    assert count == 1, "A synced idle observation must commit once."
    _assert_summary(caplog, committed="1")


@pytest.mark.asyncio
async def test_sweep_summary_counts_one_catalogue_change(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A revision change during a read increments only catalogue_changed."""
    reconciler: StaleActiveReconciler | None = None

    async def observed(_session_id: str, _revision: int) -> ObservedSession:
        """Advance the catalogue revision before returning an idle result.

        Returns
        -------
        ObservedSession
            The synced idle result that the changed fence must reject.
        """
        await asyncio.sleep(0)
        assert reconciler is not None, "The reconciler must be bound before reading."
        reconciler.note_catalogue(frozenset({"s1"}))
        return idle_observation()

    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(observed)) as (
            active,
            generation,
            _watermark,
        ),
    ):
        reconciler = active
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            count = await reconcile_all(active, generation)
    assert count == 0, "A changed catalogue revision must refuse the commit."
    _assert_summary(caplog, catalogue_changed="1")


@pytest.mark.asyncio
async def test_sweep_summary_counts_one_missing_projection(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A guarded write reporting a missing projection counts as missing."""
    observed = mock.AsyncMock(return_value=idle_observation())
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(observed)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        with (
            mock.patch.object(
                store,
                "reconcile_stale_observation",
                new=mock.AsyncMock(return_value=Rejected("missing")),
            ),
            caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        ):
            count = await reconcile_all(reconciler, generation)
    assert count == 0, "A missing projection cannot commit."
    _assert_summary(caplog, rejected="1", missing="1")


@pytest.mark.asyncio
async def test_sweep_summary_counts_one_preserved_evidence_refusal(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A read that would erase a failed turn counts as preserved evidence."""
    observed = mock.AsyncMock(return_value=idle_observation())
    failed_turn = Turn("t-old", "failed", error="Provider timed out")
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(
            store,
            setup=_SeededReconcilerSetup(seed=_SeededSession(latest_turn=failed_turn)),
            reader_factory=stub_reader_factory(observed),
        ) as (reconciler, generation, _watermark),
    ):
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            count = await reconcile_all(reconciler, generation)
    assert count == 0, "Preserved failed evidence must refuse the idle commit."
    _assert_summary(caplog, rejected="1", refused_preserved_evidence="1")


@pytest.mark.parametrize("change", _CHANGES.values(), ids=_CHANGES)
@pytest.mark.asyncio
async def test_a_superseded_read_never_commits(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    change: cabc.Callable[[StaleActiveReconciler], None],
) -> None:
    """Change the catalogue during a read: nothing may reach the store."""
    reads: list[str] = []

    async def observe(session_id: str, _revision: int) -> ObservedSession:
        """Change the catalogue during the read, then report the session idle.

        Returns
        -------
        ObservedSession
            A result that only the original catalogue may publish.
        """
        reads.append(session_id)
        await asyncio.sleep(0)
        change(reconciler)
        return idle_observation(session_id)

    async with storage_support.opened_store(tmp_path) as store:
        generation = await seed_stale_sessions(store, _SESSIONS)
        reconciler = StaleActiveReconciler(
            store,
            "leynos",
            StaleActiveOptions(reader_factory=stub_reader_factory(observe)),
        )
        reconciler.note_catalogue(frozenset(_SESSIONS))
        commits: list[WatermarkObservation] = []
        with (
            mock.patch.object(
                store,
                "reconcile_stale_observation",
                new=mock.AsyncMock(side_effect=commits.append),
            ),
            caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        ):
            async with reconciler.owned_reader() as reader:
                has_committed = await reconciler.reconcile_session(
                    _SESSIONS[0], generation, reader=reader
                )
    assert reads == [_SESSIONS[0]], "The chosen read must happen."
    assert not has_committed, "A superseded read must not commit."
    assert not commits, "Commit nothing from the superseded catalogue."
    _assert_summary(caplog, catalogue_changed="1")
