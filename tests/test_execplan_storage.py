"""Check that a plan lookup survives a failed or damaged cache."""

import contextlib
import logging
import sqlite3
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
from diagnostic_assertions import drain
from roadmap_worker_support import storage_error
from studio_support import linked_reader, studio_transport

from ishiban import studio_service
from ishiban.studio_responses import StudioResponse
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_REPO = "leynos/ishiban"
_FOUND = StudioResponse({"plan": None}, "found")
_WARNING = "Studio plan lookup unavailable category=storage"


class _Plans:
    """Stand in for GitHub, but record the quota as the real lookup does."""

    def __init__(self, record_quota: mock.AsyncMock, *_: object) -> None:
        """Keep only the quota writer."""
        self._record_quota = record_quota

    async def ask_github(self, _workspace: str, _number: str) -> StudioResponse:
        """Write the quota after a successful answer.

        Returns
        -------
        StudioResponse
            A completed lookup without a plan.
        """
        await self._record_quota(mock.Mock(remaining=42, reset_at=None))
        return _FOUND


@pytest_asyncio.fixture
async def warm_studio(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> cabc.AsyncIterator[StudioService]:
    """Open a Studio whose cache already knows one accessible repository.

    Yields
    ------
    StudioService
        A service that this fixture closes.
    """
    monkeypatch.setattr(studio_service, "ExecPlans", _Plans)
    config = StudioServiceConfig(
        "ws-1",
        "leynos",
        tmp_path,
        transport_factory=studio_transport,
        lody_reader=linked_reader(_REPO),
    )
    studio = StudioService(config)
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(studio.close)
        await studio.get_repositories()
        yield studio


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["repository_statuses", "record_graphql_quota"])
@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param((storage_error(sqlite3.SQLITE_BUSY), "unavailable"), id="locked"),
        pytest.param((storage_error(sqlite3.SQLITE_CORRUPT), "found"), id="damaged"),
        pytest.param((OSError("private detail"), "unavailable"), id="unreadable"),
        pytest.param((TimeoutError("private detail"), "unavailable"), id="too-slow"),
    ],
)
async def test_a_lookup_reports_failed_storage_and_recovers_from_damage(
    warm_studio: StudioService,
    caplog: pytest.LogCaptureFixture,
    step: str,
    outcome: tuple[Exception, str],
) -> None:
    """Fail the access check, or the quota write after GitHub has answered."""
    failure, result = outcome
    before = warm_studio.cache.engine
    failing = mock.AsyncMock(
        side_effect=[failure, *[mock.DEFAULT] * 9],
        wraps=getattr(studio_service, step),
    )
    with mock.patch.object(studio_service, step, failing):
        response = await warm_studio.get_execplan(_REPO, "1.2.3")
    drain()
    is_unavailable = result == "unavailable"
    assert response.result == result, "Only damage can be repaired."
    assert warm_studio.cache.is_open_on(before) is is_unavailable, "Rebuild for damage."
    records = [r for r in caplog.records if r.name == "ishiban.studio_execplan"]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.WARNING, _WARNING)
    ] * is_unavailable, "Name the category once, and never the detail."
