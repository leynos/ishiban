"""Check how the roadmap worker records failures and survives a damaged cache."""

import contextlib
import logging
import sqlite3
import typing as typ
from unittest import mock

import diagnostic_assertions
import pytest
from sqlalchemy import exc as sa_exc
from studio_support import stub_lody_catalogues, studio_transport

from ishiban import collector_roadmaps
from ishiban.collector_roadmaps import collect_pass
from ishiban.github_app_config import GitHubRateLimitError
from ishiban.repository_access import LinkedRepositories
from ishiban.roadmap_collection import RoadmapCollection
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_github_readers import repository_statuses
from ishiban.studio_service import StudioService

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

_LOGGER = "ishiban.collector_roadmaps"
_REPO = "leynos/ishiban"


def _storage_error(code: int) -> sa_exc.DatabaseError:
    """Report one SQLite result code as SQLAlchemy does.

    Returns
    -------
    sqlalchemy.exc.DatabaseError
        For example, ``SQLITE_CORRUPT`` for a damaged page.
    """
    original = sqlite3.DatabaseError("private detail")
    original.sqlite_errorcode = code
    return sa_exc.DatabaseError("SELECT 1", {}, original)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "attempts"),
    [
        pytest.param(sqlite3.SQLITE_CORRUPT, 2, id="damaged"),
        pytest.param(sqlite3.SQLITE_BUSY, 1, id="locked"),
    ],
)
async def test_damage_during_publication_rebuilds_the_cache(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, code: int, attempts: int
) -> None:
    """Retry on a new cache that knows the repository again, but not for a lock."""
    stub_lody_catalogues(cmd_mox)
    seen: list[dict[str, str]] = []
    outcome = mock.AsyncMock(side_effect=[_storage_error(code), True])

    async def publish(repository: str) -> bool:
        """Fail the first publication after noting the access evidence.

        Returns
        -------
        bool
            True from the second attempt.
        """
        assert repository == _REPO, "Publish the linked repository only."
        seen.append(await repository_statuses(studio.cache, "ws-1"))
        return await outcome()

    studio = StudioService(
        StudioServiceConfig(
            "ws-1", "leynos", tmp_path, transport_factory=studio_transport
        )
    )
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(studio.close)
        await studio.initialize()
        before = studio.cache.engine
        await collect_pass(studio, RoadmapCollection(mock.AsyncMock(), publish))
        is_rebuilt = not studio.cache.is_open_on(before)
    assert seen == [{_REPO: "accessible"}] * attempts, "Restore access, then publish."
    assert is_rebuilt is (attempts > 1), "Only damage may discard the cache."


@pytest.mark.asyncio
async def test_a_rebuilt_cache_gets_every_roadmap_again() -> None:
    """Published siblings also lost their exports, so their checkpoints must go."""
    linked = LinkedRepositories(accessible=frozenset({"a/b", "a/c"}))
    studio = mock.Mock(
        discover_repositories=mock.AsyncMock(return_value=linked),
        rebuild_cache=mock.AsyncMock(),
    )
    damage = _storage_error(sqlite3.SQLITE_CORRUPT)
    publisher = mock.AsyncMock(side_effect=[True, damage, True, damage, True, True])
    # Without a push, only a missing checkpoint makes the worker publish again.
    quiet = mock.Mock(changes=mock.AsyncMock(return_value=None))
    collection = RoadmapCollection(quiet, publisher)
    await collect_pass(studio, collection)
    names = [call.args[0] for call in publisher.await_args_list]
    assert names == ["a/b", "a/c"] * 2, "Publish both again, and stop after that."
    publisher.reset_mock()
    await collect_pass(studio, collection)
    names = [call.args[0] for call in publisher.await_args_list]
    assert names == ["a/b", "a/c"], "The second rebuild emptied the cache too."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        (GitHubRateLimitError("a/b"), "rate_limited"),
        (TimeoutError(), "deadline"),
        (_storage_error(sqlite3.SQLITE_BUSY), "storage"),
        (ValueError("a/b"), "protocol"),
    ],
)
@pytest.mark.parametrize("step", ["check", "discovery"])
async def test_each_failure_names_its_step_and_category(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: tuple[Exception, str],
    step: str,
) -> None:
    """Operators can tell an expired quota from a locked file."""
    error, category = failure
    linked = mock.AsyncMock(
        return_value=LinkedRepositories(accessible=frozenset({"a/b"}))
    )
    collect = mock.AsyncMock(side_effect=error)
    if step == "discovery":
        linked, collect = collect, linked
    studio = mock.Mock(discover_repositories=linked, close=mock.AsyncMock())
    monkeypatch.setattr(collector_roadmaps, "StudioService", lambda _: studio)
    monkeypatch.setattr(
        collector_roadmaps, "Roadmaps", lambda *_: mock.Mock(collect=collect)
    )
    # The first wait between passes ends the worker.
    monkeypatch.setattr(
        collector_roadmaps.asyncio,
        "sleep",
        mock.AsyncMock(side_effect=InterruptedError),
    )
    with pytest.raises(InterruptedError):
        await collector_roadmaps._run(mock.Mock(), mock.AsyncMock())
    message = f"Roadmap {step} unavailable category={category}; retrying next pass."
    diagnostic_assertions.assert_warning_contract(
        caplog, [(_LOGGER, message)], secrets=["a/b", "private detail"]
    )


@pytest.mark.asyncio
async def test_retirement_records_a_count_and_no_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A confirmed loss leaves one record, and a quiet pass leaves none."""
    present = LinkedRepositories(accessible=frozenset({"a/b", "a/c"}))
    studio = mock.Mock(
        discover_repositories=mock.AsyncMock(
            side_effect=[present, LinkedRepositories(), LinkedRepositories()]
        )
    )
    collection = RoadmapCollection(mock.AsyncMock(), mock.AsyncMock(return_value=True))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        for _ in range(3):
            await collect_pass(studio, collection)
        diagnostic_assertions.drain()
    messages = [r.getMessage() for r in caplog.records if r.name == _LOGGER]
    assert messages == ["Roadmap repositories retired count=2"], "Count, never name."
