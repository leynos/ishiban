"""Batch deadlines and timings follow the injected monotonic clock alone."""

import logging
import re
import time
import typing as typ

import cyclopts
import pytest
import test_github_pr_support as support

from ishiban.cli import build_collector_github_transport
from ishiban.github_app_transport import TOTAL_TIMEOUT_SECONDS, TransportClocks

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    import httpx2

    from ishiban.github_app_transport import GitHubAppTransport

URLS = [
    "https://github.com/example/project/pull/1",
    "https://github.com/leynos/other/pull/2",
]


class Clocks:
    """Wall and monotonic seconds that move only when a test advances them."""

    def __init__(self) -> None:
        """Start both clocks at unrelated origins."""
        self.wall = time.time()
        self.monotonic = 5.0


def _transport(
    clocks: Clocks, after_request: cabc.Callable[[], None], seen: list[typ.Any]
) -> GitHubAppTransport:
    """Build a two-installation App client that runs a hook per GraphQL request.

    Returns
    -------
    GitHubAppTransport
        Client reading both supplied clocks.
    """
    respond = support.make_alias_graphql_handler(seen)

    def handler(request: httpx2.Request) -> httpx2.Response:
        """Answer one group, then advance the clocks.

        Returns
        -------
        httpx2.Response
            Complete metadata for the requested aliases.
        """
        response = respond(request)
        after_request()
        return response

    return support.make_mock_app_client(
        ("example", "leynos"),
        handler,
        clocks=TransportClocks(
            wall=lambda: clocks.wall, monotonic=lambda: clocks.monotonic
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("budget", "elapsed", "logged_ms"),
    [
        (None, TOTAL_TIMEOUT_SECONDS, 45_000),
        (10.0, 10.0, 10_000),
        (90.0, TOTAL_TIMEOUT_SECONDS, 45_000),
        (None, 75.0, 60_000),
    ],
    ids=["total", "shorter-budget", "budget-cannot-extend", "logged-time-is-capped"],
)
async def test_batch_deadline_and_timing_use_the_monotonic_clock(
    caplog: pytest.LogCaptureFixture,
    budget: float | None,
    elapsed: float,
    logged_ms: int,
) -> None:
    """Reaching the deadline keeps the first group and never requests the second."""
    clocks, seen = Clocks(), []

    def advance() -> None:
        """Consume the whole budget during the first group."""
        clocks.monotonic += elapsed

    transport = _transport(clocks, advance, seen)
    try:
        with caplog.at_level(logging.DEBUG, logger="ishiban.github_app_transport"):
            result, code = await transport.read_pr_batch(URLS, budget_seconds=budget)
    finally:
        await transport.close()
    assert len(seen) == 1, "An expired batch must not request another group."
    assert (code, result.partial_failure) == (1, "deadline"), (
        "Expiry must mark the batch partial."
    )
    assert set(result.data or {}) == {"p0"}, "The completed group must survive."
    timings = re.findall(r"outcome=(\w+) elapsed_ms=(\d+)", caplog.text)
    assert timings == [("partial", str(logged_ms))], (
        "The single timing must come from the injected clock."
    )


@pytest.mark.asyncio
async def test_wall_clock_correction_does_not_expire_a_batch() -> None:
    """A time-service step past the timeout must not discard live work."""
    clocks, seen = Clocks(), []

    def step_wall_clock() -> None:
        """Move wall time past the batch timeout without elapsed time."""
        clocks.wall += TOTAL_TIMEOUT_SECONDS + 15

    transport = _transport(clocks, step_wall_clock, seen)
    try:
        result, code = await transport.read_pr_batch(URLS)
    finally:
        await transport.close()
    assert (code, set(result.data or {})) == (0, {"p0", "p1"}), (
        "Only elapsed monotonic time may expire a batch."
    )


@pytest.mark.asyncio
async def test_collector_transport_reads_the_supplied_environment(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the injected mapping can override the settings file."""
    invalid = {"ISHIBAN_GITHUB_APP_ID": "not-a-number"}
    directory = support.write_test_github_app_config(tmp_path / "config")
    with pytest.raises(cyclopts.ValidationError, match="github_app"):
        build_collector_github_transport(directory, environ=invalid)
    monkeypatch.setenv("ISHIBAN_GITHUB_APP_ID", invalid["ISHIBAN_GITHUB_APP_ID"])
    transport = build_collector_github_transport(directory, environ={})
    await transport.close()
