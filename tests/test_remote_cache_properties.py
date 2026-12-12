"""Verify LRU eviction and cascade-delete invariants for remote-cache.sqlite3."""

import asyncio
import contextlib
import dataclasses as dc
import tempfile
from pathlib import Path

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_queries import (
    CachedCommentWrite,
    CachedInstallationWrite,
    CachedIssueWrite,
    CachedRepositoryWrite,
    list_cached_issues,
    replace_issue_comments,
    touch_issue_access,
    upsert_installation,
    upsert_issues,
    upsert_repository,
)

_CAP = 6


@dc.dataclass(slots=True)
class _ModelIssue:
    """Reference LRU model entry for one cached issue."""

    number: int
    last_accessed_at: str


class RemoteCacheLruMachine(RuleBasedStateMachine):
    """Stateful model verifying VER-003 row caps, LRU order, and zero orphans."""

    def __init__(self) -> None:
        """Create an isolated temporary cache directory and event loop."""
        super().__init__()
        self._loop = asyncio.new_event_loop()
        self._stack = contextlib.ExitStack()
        directory = self._stack.enter_context(tempfile.TemporaryDirectory())
        self._store = RemoteCacheStore(Path(directory), max_cached_issues=_CAP)
        self._tick = 0
        self._model: dict[int, _ModelIssue] = {}
        self.init_store()

    def _next_ts(self) -> str:
        """Return a strictly increasing ISO-8601 timestamp string.

        Returns
        -------
        str
            Monotonic UTC timestamp string.
        """
        self._tick += 1
        return f"2026-12-11T20:00:{self._tick:06d}Z"

    def init_store(self) -> None:
        """Initialize the disposable cache and seed one installation + repository."""
        self._loop.run_until_complete(self._store.initialize())
        ts = self._next_ts()
        self._loop.run_until_complete(
            upsert_installation(
                self._store,
                CachedInstallationWrite(
                    installation_id=1,
                    app_id=6169224,
                    account_login="leynos",
                    account_type="User",
                    repository_selection="all",
                    fetched_at=ts,
                ),
            )
        )
        self._loop.run_until_complete(
            upsert_repository(
                self._store,
                CachedRepositoryWrite(
                    repository="leynos/ishiban",
                    installation_id=1,
                    access_status="accessible",
                    is_private=False,
                    fetched_at=ts,
                ),
            )
        )

    @rule(number=st.integers(min_value=1, max_value=14))
    def write_issue(self, number: int) -> None:
        """Upsert one issue with one child comment and enforce the LRU cap."""
        ts = self._next_ts()
        self._loop.run_until_complete(
            upsert_issues(
                self._store,
                [
                    CachedIssueWrite(
                        repository="leynos/ishiban",
                        issue_number=number,
                        node_id=f"I_{number}",
                        title=f"Issue {number}",
                        state="open",
                        url=f"https://github.com/leynos/ishiban/issues/{number}",
                        body_markdown=f"Body {number}",
                        comment_count=1,
                        created_at=ts,
                        updated_at=ts,
                        fetched_at=ts,
                    )
                ],
            )
        )
        self._loop.run_until_complete(
            replace_issue_comments(
                self._store,
                "leynos/ishiban",
                number,
                [
                    CachedCommentWrite(
                        comment_node_id=f"C_{number}",
                        author_login="leynos",
                        body_markdown="Note",
                        has_combined_agent_prompt=False,
                        created_at=ts,
                        updated_at=ts,
                        fetched_at=ts,
                    )
                ],
            )
        )
        self._model[number] = _ModelIssue(number=number, last_accessed_at=ts)
        while len(self._model) > _CAP:
            oldest = min(self._model.values(), key=lambda item: item.last_accessed_at)
            del self._model[oldest.number]

    @rule(number=st.integers(min_value=1, max_value=14))
    def access_issue(self, number: int) -> None:
        """Refresh ``last_accessed_at`` when reading an existing cached issue."""
        ts = self._next_ts()
        self._loop.run_until_complete(
            touch_issue_access(self._store, "leynos/ishiban", number, ts)
        )
        if number in self._model:
            self._model[number].last_accessed_at = ts

    @invariant()
    def check_bounds_and_orphans(self) -> None:
        """Issue count never exceeds cap, matches LRU model, and leaves no orphans."""
        rows = self._loop.run_until_complete(
            list_cached_issues(self._store, repository="leynos/ishiban")
        )
        actual_numbers = {row["issueNumber"] for row in rows}
        assert len(rows) <= _CAP, "Cached issue count must stay within LRU cap."
        assert actual_numbers == set(self._model), (
            "SQLite LRU eviction must match the reference oldest-access model."
        )
        orphan_count = self._loop.run_until_complete(
            self._store.count_orphan_comments()
        )
        assert orphan_count == 0, "Cascade deletes must leave zero orphan comments."

    def teardown(self) -> None:
        """Close the SQLite engine, event loop, and temporary directory."""
        self._loop.run_until_complete(self._store.close())
        self._loop.close()
        self._stack.close()
        super().teardown()


TestRemoteCacheLru = RemoteCacheLruMachine.TestCase
TestRemoteCacheLru.settings = settings(
    max_examples=20, stateful_step_count=18, deadline=None
)
