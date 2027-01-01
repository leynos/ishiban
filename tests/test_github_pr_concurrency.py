"""Run pull request batches together, within fixed limits (#178)."""

import asyncio
import typing as typ

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.github_app_config import GitHubRateLimitError
from ishiban.github_app_http import (
    GitHubDefaultBranchRef,
    GitHubPR,
    GitHubRepository,
    GitHubResult,
)
from ishiban.github_pr import BATCH_CONCURRENCY, read_pull_requests

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_pr import PullRequestLookupResult

BATCH = 40


class _ControlledGitHub:
    """Answer each batch only when the test says so."""

    def __init__(
        self, *, failures: dict[int, Exception] | None = None, stuck: int = -1
    ) -> None:
        """Choose the batches that fail, and one that never answers."""
        self.failures = failures or {}
        self.stuck = stuck
        self.started: list[int] = []
        self.cancelled: list[int] = []
        self.known: dict[int, dict[str, str]] = {}
        self.running = 0
        self.peak = 0
        self.turns: dict[int, int] = {}
        self.is_stuck = asyncio.Event()
        self.release = asyncio.Event()
        self.defaults: dict[int, str] = {}

    async def __call__(
        self, urls: list[str], *, known_defaults: cabc.Mapping[str, str]
    ) -> tuple[GitHubResult, int]:
        """Answer with one title that names the batch.

        Returns
        -------
        tuple
            One batch of facts and a successful status.

        Raises
        ------
        asyncio.CancelledError
            If the lookup ends this batch, which the test then sees.
        """
        index = (int(urls[0].rsplit("/", 1)[1]) - 1) // BATCH
        self.started.append(index)
        self.known[index] = dict(known_defaults)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            for _ in range(self.turns.get(index, 1)):
                await asyncio.sleep(0)
            if index == self.stuck:
                self.is_stuck.set()
                await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.append(index)
            raise
        finally:
            self.running -= 1
        if index in self.failures:
            raise self.failures[index]
        pull_request = GitHubPR(f"Batch {index}", "OPEN", is_draft=False)
        name = self.defaults.get(index)
        repository = GitHubRepository(
            pull_request=pull_request,
            default_branch_ref=GitHubDefaultBranchRef(name) if name else None,
        )
        return GitHubResult(data={"p0": repository}), 0


def _assert_gap(result: PullRequestLookupResult, urls: list[str]) -> None:
    """Expect five batches, of which the third has timed out."""
    kept = [urls[index * BATCH] for index in (0, 1, 3, 4)]
    assert list(result.records) == kept, "Keep the other batches."
    assert result.is_partial, "One batch is missing."
    assert result.failure == "deadline", "Say why."


def _urls(batches: int) -> list[str]:
    """Fill ``batches`` whole batches.

    Returns
    -------
    list of str
        Pull request URLs, numbered from one.
    """
    return [
        f"https://github.com/example/project/pull/{number + 1}"
        for number in range(batches * BATCH)
    ]


@pytest.mark.asyncio
@given(
    turns=st.lists(st.integers(0, 6), min_size=1, max_size=12),
)
async def test_batches_stay_within_the_limit_and_merge_in_input_order(
    turns: list[int],
) -> None:
    """Which batch finishes first changes neither the order nor the load."""
    github = _ControlledGitHub()
    github.turns = dict(enumerate(turns))
    urls = _urls(len(turns))
    result = await read_pull_requests(urls, transport=github)
    assert github.peak <= BATCH_CONCURRENCY, "Never exceed the limit."
    assert list(result.records) == urls[::BATCH], "Keep the input order."
    assert result.failure is None, "Every batch answered."


@pytest.mark.asyncio
async def test_the_limit_is_used_after_a_first_batch_that_runs_alone() -> None:
    """One slow batch holds one place, and the others continue."""
    github = _ControlledGitHub(stuck=0)
    github.turns = {1: 50}
    task = asyncio.create_task(read_pull_requests(_urls(10), transport=github))
    await github.is_stuck.wait()
    for _ in range(20):
        await asyncio.sleep(0)
    assert github.started == [0], "Learn from the first batch before the others."
    github.release.set()
    await task
    assert github.peak == BATCH_CONCURRENCY, "Use the whole limit."
    assert github.started == list(range(10)), "Start batches in input order."


@pytest.mark.asyncio
@pytest.mark.parametrize("finder", [1, 2], ids=["earlier", "later"])
async def test_batches_share_a_default_branch_that_one_of_them_finds(
    finder: int,
) -> None:
    """Without it, the board would compare the pull request with ``main``."""
    github = _ControlledGitHub()
    github.defaults = {finder: "trunk"}
    github.turns = {finder: 10}
    urls = _urls(3)
    result = await read_pull_requests(urls, transport=github)
    assert [result.records[url].default_branch_name for url in urls[::BATCH]] == [
        "trunk"
    ] * 3, "Every batch names the same repository."


@pytest.mark.asyncio
async def test_a_failed_batch_leaves_the_others() -> None:
    """The gap is visible and the facts beside it survive."""
    github = _ControlledGitHub(failures={2: TimeoutError("slow")})
    urls = _urls(5)
    result = await read_pull_requests(urls, transport=github)
    _assert_gap(result, urls)


@pytest.mark.asyncio
async def test_a_rate_limit_starts_nothing_more_and_keeps_running_batches() -> None:
    """Batches that GitHub already accepted may finish."""
    refusal = GitHubRateLimitError("limited", retry_after_seconds=300)
    github = _ControlledGitHub(failures={1: refusal, 2: OSError("offline")})
    github.turns = {3: 5, 4: 5}
    urls = _urls(12)
    result = await read_pull_requests(urls, transport=github)
    assert github.started == [0, 1, 2, 3, 4], "Start nothing after the refusal."
    assert list(result.records) == [urls[n * BATCH] for n in (0, 3, 4)], (
        "Keep what GitHub answered."
    )
    assert result.failure == "rate_limited", "The refusal decides what happens next."


@pytest.mark.asyncio
async def test_the_deadline_keeps_finished_batches(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stuck batch is cancelled, and the collector can publish the rest."""
    github = _ControlledGitHub(stuck=2)
    urls = _urls(5)
    result = await read_pull_requests(urls, transport=github, limit_seconds=0.05)
    assert github.cancelled == [2], "Leave nothing running."
    _assert_gap(result, urls)
    assert "https://" not in caplog.text, "Keep URLs out of the log."


@pytest.mark.asyncio
async def test_cancelling_the_lookup_cancels_its_batches() -> None:
    """A collector that stops leaves no request behind."""
    github = _ControlledGitHub(stuck=1)
    task = asyncio.create_task(read_pull_requests(_urls(3), transport=github))
    await github.is_stuck.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert github.cancelled, "Cancel the running batch."
    assert github.running == 0, "Wait until it has stopped."


@pytest.mark.asyncio
async def test_a_deadline_of_the_caller_is_not_hidden() -> None:
    """Only this lookup's own limit turns into a partial result."""
    github = _ControlledGitHub(stuck=0)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await read_pull_requests(_urls(1), transport=github)
