"""Verify shared default-branch synchronization diagnostics."""

import logging
import typing as typ

import pytest
from default_store_support import FailingReadStore, FailingWriteStore
from diagnostic_assertions import assert_warning_contract
from test_pull_requests import RecordingStore

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_defaults import (
    SharedDefaultsStatus,
    persist_shared_defaults,
    seed_shared_defaults,
)
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.protocol import Catalogue

if typ.TYPE_CHECKING:
    from ishiban.storage import Store

LOGGER = logging.getLogger("ishiban.collector")


@pytest.mark.asyncio
async def test_seed_shared_defaults_logs_storage_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unreadable shared store emits one bounded category."""
    cache = DefaultBranchCache()

    with caplog.at_level(logging.WARNING, logger="ishiban.collector"):
        status = await seed_shared_defaults(
            typ.cast("Store", FailingReadStore()), cache, logger=LOGGER
        )

    assert status is SharedDefaultsStatus.STORAGE, (
        "An unreadable shared store must return an explicit storage status."
    )
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.collector",
                "Shared default branches unavailable category=storage",
            )
        ],
    )


@pytest.mark.asyncio
async def test_persist_shared_defaults_logs_storage_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unwritable shared store emits one bounded category."""
    cache = DefaultBranchCache()
    cache.remember("example/project", "main")

    with caplog.at_level(logging.WARNING, logger="ishiban.collector"):
        status = await persist_shared_defaults(
            typ.cast("Store", FailingWriteStore()), cache, logger=LOGGER
        )

    assert status is SharedDefaultsStatus.STORAGE, (
        "An unwritable shared store must return an explicit storage status."
    )
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.collector",
                "Shared default branches not saved category=storage",
            )
        ],
    )


@pytest.mark.asyncio
async def test_collector_records_a_storage_defaults_status() -> None:
    """The collector exposes a degraded shared-default synchronization."""
    collector = Collector(
        typ.cast("Store", FailingReadStore()),
        "workspace",
        options=CollectorOptions(github=False),
    )

    await collector.reconcile(Catalogue(ok=True, workspace_id="workspace", sessions=[]))

    assert collector.defaults_status is SharedDefaultsStatus.STORAGE, (
        "A failed seed must leave an explicit storage status on the collector."
    )


@pytest.mark.asyncio
async def test_reconcile_emits_fixed_default_cache_outcomes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An operator can read bounded cache outcomes after reconciliation."""
    now = [0.0]
    cache = DefaultBranchCache(clock=lambda: now[0], ttl_seconds=10.0, capacity=2)
    assert cache.get("private/missing") is None, "Set up a cold cache miss."
    cache.remember("private/one", "main")
    assert cache.get("private/one") == "main", "Set up one cache hit."
    now[0] = 11.0
    assert cache.get("private/one") is None, "Set up an expired read."
    cache.remember("private/two", "main")
    cache.remember("private/three", "main")
    cache.remember("private/four", "main")
    collector = Collector(
        typ.cast("Store", RecordingStore()),
        "workspace",
        options=CollectorOptions(github=False, default_branches=cache),
    )

    with caplog.at_level(logging.INFO, logger="ishiban.collector"):
        await collector.reconcile(
            Catalogue(ok=True, workspace_id="workspace", sessions=[])
        )

    diagnostics = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.collector" and record.levelno == logging.INFO
    ]
    assert len(diagnostics) == 1, "Each reconciliation emits one cache summary."
    for key, count in cache.outcome_counts().items():
        assert f"{key}={count}" in diagnostics[0], (
            "Only fixed cache outcome keys and their bounded counts are logged."
        )
    assert "private" not in diagnostics[0], (
        "Repository identities stay out of diagnostics."
    )
