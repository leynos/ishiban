"""Check when Studio reads GitHub again as its injected clock moves."""

import datetime as dt
import typing as typ

import pytest
from studio_support import stub_lody_catalogues, studio_transport

from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

_START = dt.datetime(2026, 12, 11, 21, tzinfo=dt.UTC)
_REPOSITORY = "leynos/ishiban"
_LIST_PATH = f"/repos/{_REPOSITORY}/issues"


async def _issue_reads(
    cache_directory: pathlib.Path, offsets: tuple[int, ...], *, rate_limited: bool
) -> list[tuple[object, int]]:
    """List issues at each offset, in seconds, from one fixed start.

    Returns
    -------
    list[tuple[object, int]]
        Each response's freshness, and the GitHub list reads made by then.
    """
    moment = _START
    calls: list[str] = []
    service = StudioService(
        StudioServiceConfig(
            workspace_id="ws-1",
            workspace_slug="leynos",
            cache_directory=cache_directory,
            transport_factory=lambda: studio_transport(
                rate_limited=rate_limited, calls=calls
            ),
            clock=CacheClock(lambda: moment),
        )
    )
    seen: list[tuple[object, int]] = []
    try:
        for offset in offsets:
            moment = _START + dt.timedelta(seconds=offset)
            reply = await service.get_issues(repository=_REPOSITORY)
            seen.append((reply.payload["freshness"], calls.count(_LIST_PATH)))
    finally:
        await service.close()
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rate_limited", "steps"),
    [
        (False, {0: ("refreshed", 1), 299: ("cached", 1), 300: ("revalidated", 2)}),
        (True, {0: ("stale", 1), 59: ("stale", 1), 60: ("stale", 2)}),
    ],
    ids=["expiry", "retry-after"],
)
async def test_studio_reads_github_again_only_when_due(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
    steps: dict[int, tuple[str, int]],
    *,
    rate_limited: bool,
) -> None:
    """The injected clock alone decides when a stored result stops holding."""
    stub_lody_catalogues(cmd_mox)
    cache = tmp_path / "cache"
    seen = await _issue_reads(cache, tuple(steps), rate_limited=rate_limited)
    assert seen == list(steps.values()), "Wait for the exact expiry or retry time."


def test_default_clock_stamps_cache_rows_in_utc() -> None:
    """Cache timestamps keep the Z suffix that stored rows compare against."""
    before = dt.datetime.now(dt.UTC)
    stamp = CacheClock().now_iso()
    after = dt.datetime.now(dt.UTC)

    assert stamp.endswith("Z"), f"expected a Z suffix: {stamp!r}"
    parsed = dt.datetime.fromisoformat(stamp)
    assert parsed.utcoffset() == dt.timedelta(0), f"expected UTC: {stamp!r}"
    assert before <= parsed <= after, f"expected the current time: {stamp!r}"
