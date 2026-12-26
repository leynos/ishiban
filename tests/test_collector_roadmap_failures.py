"""Check how the roadmap worker records failures and survives a damaged cache."""

import contextlib
import logging
import sqlite3
import time
import typing as typ
from unittest import mock

import diagnostic_assertions
import pytest
from roadmap_worker_support import scripted_studio, storage_error
from sqlalchemy import exc as sa_exc
from studio_support import linked_reader, stub_lody_catalogues, studio_transport

from ishiban import collector_roadmaps, studio_service
from ishiban.collector_roadmaps import RoadmapSchedule, collect_pass
from ishiban.github_app_config import GitHubRateLimitError
from ishiban.repository_access import LinkedRepositories
from ishiban.roadmap_collection import RoadmapCollection
from ishiban.storage.remote_cache_repositories import repository_statuses
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_service import StudioService

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

_LOGGER = "ishiban.collector_roadmaps"
_REPO = "leynos/ishiban"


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
    outcome = mock.AsyncMock(side_effect=[storage_error(code), True])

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
        await collect_pass(
            studio, RoadmapCollection(mock.AsyncMock(), publish), time.monotonic
        )
        is_rebuilt = not studio.cache.is_open_on(before)
    assert seen == [{_REPO: "accessible"}] * attempts, "Restore access, then publish."
    assert is_rebuilt is (attempts > 1), "Only damage may discard the cache."


@pytest.mark.asyncio
async def test_a_rebuilt_cache_gets_every_roadmap_again() -> None:
    """Published siblings also lost their exports, so their checkpoints must go."""
    linked = LinkedRepositories(accessible=frozenset({"a/b", "a/c"}))
    studio = scripted_studio(mock.AsyncMock(return_value=linked))
    damage = storage_error(sqlite3.SQLITE_CORRUPT)
    publisher = mock.AsyncMock(side_effect=[True, damage, True, damage, True, True])
    # Without a push, only a missing checkpoint makes the worker publish again.
    quiet = mock.Mock(changes=mock.AsyncMock(return_value=None))
    collection = RoadmapCollection(quiet, publisher)
    await collect_pass(studio, collection, time.monotonic)
    names = [call.args[0] for call in publisher.await_args_list]
    assert names == ["a/b", "a/c"] * 2, "Publish both again, and stop after that."
    publisher.reset_mock()
    await collect_pass(studio, collection, time.monotonic)
    names = [call.args[0] for call in publisher.await_args_list]
    assert names == ["a/b", "a/c"], "The second rebuild emptied the cache too."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "errors",
    [
        pytest.param([sqlite3.SQLITE_CORRUPT], id="discovery-recovers"),
        pytest.param([sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_BUSY], id="retry-fails"),
    ],
)
async def test_damage_during_discovery_publishes_again(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, errors: list[int]
) -> None:
    """An unchanged feed must not hide that discovery replaced the exports."""
    studio = StudioService(
        StudioServiceConfig(
            "ws-1",
            "leynos",
            tmp_path,
            transport_factory=studio_transport,
            lody_reader=linked_reader(_REPO),
        )
    )
    quiet = mock.Mock(changes=mock.AsyncMock(return_value=None))
    publisher = mock.AsyncMock(return_value=True)
    collection = RoadmapCollection(quiet, publisher)
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(studio.close)
        for _ in range(2):
            await collect_pass(studio, collection, lambda: 0.0)
        assert publisher.await_count == 1, "A quiet pass publishes nothing."
        failing = mock.AsyncMock(
            side_effect=[*map(storage_error, errors), *[mock.DEFAULT] * 9],
            wraps=repository_statuses,
        )
        monkeypatch.setattr(studio_service, "repository_statuses", failing)
        with contextlib.suppress(sa_exc.DatabaseError):
            await collect_pass(studio, collection, lambda: 0.0)
        if len(errors) > 1:
            await collect_pass(studio, collection, lambda: 0.0)
    assert publisher.await_count == 2, "The new file needs the roadmap once more."


@pytest.mark.asyncio
async def test_a_failed_rebuild_still_forgets_the_lost_exports() -> None:
    """The old file is gone even when the new one cannot open."""
    linked = LinkedRepositories(accessible=frozenset({"a/b", "a/c"}))
    studio = scripted_studio(mock.AsyncMock(return_value=linked))
    replace = studio.rebuild_cache.side_effect

    def fail(damaged: object) -> None:
        """Discard the file, then fail as a full disk would.

        Raises
        ------
        OSError
            Always.
        """
        replace(damaged)
        message = "disk full"
        raise OSError(message)

    studio.rebuild_cache.side_effect = fail
    damage = storage_error(sqlite3.SQLITE_CORRUPT)
    publisher = mock.AsyncMock(side_effect=[True, damage, True, True])
    quiet = mock.Mock(changes=mock.AsyncMock(return_value=None))
    collection = RoadmapCollection(quiet, publisher)
    with pytest.raises(OSError, match="disk full"):
        await collect_pass(studio, collection, lambda: 0.0)
    await collect_pass(studio, collection, lambda: 0.0)
    names = [call.args[0] for call in publisher.await_args_list]
    assert names == ["a/b", "a/c"] * 2, "Publish the sibling again too."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        (GitHubRateLimitError("a/b"), "rate_limited"),
        (TimeoutError(), "deadline"),
        (storage_error(sqlite3.SQLITE_BUSY), "storage"),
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
    studio = scripted_studio(linked)
    monkeypatch.setattr(collector_roadmaps, "StudioService", lambda _: studio)
    monkeypatch.setattr(
        collector_roadmaps, "compose_roadmaps", lambda *_: mock.Mock(collect=collect)
    )
    # The first wait between passes ends the worker.
    schedule = RoadmapSchedule(sleep=mock.AsyncMock(side_effect=InterruptedError))
    with pytest.raises(InterruptedError):
        await collector_roadmaps._run(mock.Mock(), mock.AsyncMock(), schedule)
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
    lost = LinkedRepositories()
    studio = scripted_studio(mock.AsyncMock(side_effect=[present, lost, lost]))
    collection = RoadmapCollection(mock.AsyncMock(), mock.AsyncMock(return_value=True))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        for _ in range(3):
            await collect_pass(studio, collection, time.monotonic)
        diagnostic_assertions.drain()
    messages = [r.getMessage() for r in caplog.records if r.name == _LOGGER]
    assert messages == ["Roadmap repositories retired count=2"], "Count, never name."
