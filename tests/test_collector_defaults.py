"""Verify shared default-branch synchronization diagnostics."""

import logging
import typing as typ

import pytest
from default_store_support import FailingReadStore, FailingWriteStore
from diagnostic_assertions import assert_warning_contract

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
