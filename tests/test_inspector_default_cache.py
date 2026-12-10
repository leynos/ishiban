"""Verify shared default-branch seeding for inspector lookups."""

import asyncio
import logging
import typing as typ

import pytest
from default_store_support import FailingReadStore, FailingWriteStore
from diagnostic_assertions import assert_warning_contract

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.inspector_api import _seed_shared_defaults, publish_shared_defaults
from ishiban.pull_request_details import PullRequestTitles

if typ.TYPE_CHECKING:
    from ishiban.storage import Store


class BlockingWriteStore:
    """Capture shared-default writes and hold the first until released."""

    def __init__(self, started: asyncio.Event, release: asyncio.Event) -> None:
        """Bind the events and start with no captured writes."""
        self.started = started
        self.release = release
        self.writes: list[dict[str, tuple[str, float, float]]] = []

    async def remember_repository_defaults(
        self, values: dict[str, tuple[str, float, float]]
    ) -> None:
        """Capture one write, holding the first until the test releases it."""
        self.writes.append(dict(values))
        if len(self.writes) == 1:
            self.started.set()
            await self.release.wait()


def test_shared_defaults_seed_the_inspector_cache() -> None:
    """A shared fact seeds the inspector cache used by its lookups."""
    cache = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: 100.0)
    reader = PullRequestTitles(default_branches=cache)

    reader.seed_defaults({"example/project": ("main", 100.0, 100.0)})

    assert cache.get("example/project") == "main", (
        "The inspector must reuse a fresh shared repository default."
    )


@pytest.mark.asyncio
async def test_publish_drains_discoveries_made_during_write() -> None:
    """A discovery during a pending write is published in the same sync."""
    cache = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: 100.0)
    cache.remember("example/one", "main")
    reader = PullRequestTitles(default_branches=cache)
    started = asyncio.Event()
    release = asyncio.Event()
    store = BlockingWriteStore(started, release)

    task = asyncio.create_task(
        publish_shared_defaults(typ.cast("Store", store), reader)
    )
    await started.wait()
    cache.remember("example/two", "develop")
    release.set()
    await task

    assert store.writes[0] == {"example/one": ("main", 100.0, 100.0)}, (
        "The first write must snapshot the facts available at start."
    )
    assert set(store.writes[-1]) == {"example/one", "example/two"}, (
        "The sync must publish facts discovered during a pending write."
    )


@pytest.mark.asyncio
async def test_inspector_shared_default_failures_emit_bounded_categories(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unreadable or unwritable shared defaults emit bounded categories."""
    reader = PullRequestTitles(default_branches=DefaultBranchCache())

    with caplog.at_level(logging.WARNING, logger="ishiban.inspector_api"):
        await _seed_shared_defaults(typ.cast("Store", FailingReadStore()), reader)
        await publish_shared_defaults(typ.cast("Store", FailingWriteStore()), reader)

    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.inspector_api",
                "PR target defaults unavailable category=storage",
            ),
            (
                "ishiban.inspector_api",
                "PR target defaults not saved category=storage",
            ),
        ],
    )
