"""Verify shared default-branch seeding for inspector lookups."""

import logging
import typing as typ

import pytest
from default_store_support import FailingReadStore, FailingWriteStore
from diagnostic_assertions import assert_warning_contract

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.inspector_api import _publish_shared_defaults, _seed_shared_defaults
from ishiban.pull_request_details import PullRequestTitles

if typ.TYPE_CHECKING:
    from ishiban.storage import Store


def test_shared_defaults_seed_the_inspector_cache() -> None:
    """A shared fact seeds the inspector cache used by its lookups."""
    cache = DefaultBranchCache(clock=lambda: 10.0, wall_clock=lambda: 100.0)
    reader = PullRequestTitles(default_branches=cache)

    reader.seed_defaults({"example/project": ("main", 100.0, 100.0)})

    assert cache.get("example/project") == "main", (
        "The inspector must reuse a fresh shared repository default."
    )


@pytest.mark.asyncio
async def test_inspector_shared_default_failures_emit_bounded_categories(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unreadable or unwritable shared defaults emit bounded categories."""
    reader = PullRequestTitles(default_branches=DefaultBranchCache())

    with caplog.at_level(logging.WARNING, logger="ishiban.inspector_api"):
        await _seed_shared_defaults(typ.cast("Store", FailingReadStore()), reader)
        await _publish_shared_defaults(typ.cast("Store", FailingWriteStore()), reader)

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
