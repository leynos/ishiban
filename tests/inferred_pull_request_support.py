"""Script Git and GitHub for tests of inferred pull requests."""

import asyncio
import dataclasses as dc
import pathlib
import typing as typ

import pytest

from ishiban.inferred_pull_requests import InferredPullRequests
from ishiban.pr_inference import BranchPullRequest, Inference, Upstream

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_branch_prs import Answers

FIX = Upstream("leynos/ishiban", "fix")
OTHER = Upstream("leynos/ishiban", "other")
PULL_URL = "https://github.com/leynos/ishiban/pull/"


def pull(number: int, status: str = "open") -> BranchPullRequest:
    """Describe one pull request.

    Returns
    -------
    BranchPullRequest
        Its number also orders its creation time.
    """
    return BranchPullRequest(
        f"2026-01-{number:02}", number, f"{PULL_URL}{number}", status
    )


@dc.dataclass(slots=True)
class World:
    """Script Git, GitHub and time for one collector."""

    now: float = 1000.0
    tracked: dict[str, Inference | None] = dc.field(default_factory=dict)
    pulls: Answers = dc.field(default_factory=dict)
    failure: Exception | None = None
    asked: list[list[Upstream]] = dc.field(default_factory=list)
    checked: list[str] = dc.field(default_factory=list)
    git_seconds: float = 0.0

    def track(self, session_id: str, upstream: Upstream | None) -> None:
        """Give a session a local worktree with this upstream."""
        self.tracked[session_id] = Inference(upstream, is_confirmed=upstream is None)

    async def worktrees(self) -> dict[str, pathlib.Path]:
        """List scripted worktrees.

        Returns
        -------
        dict
            One path for each session.
        """
        return await asyncio.sleep(0, {key: pathlib.Path(key) for key in self.tracked})

    def service(self) -> InferredPullRequests:
        """Start a collector's service, as after a restart.

        Returns
        -------
        InferredPullRequests
            A service with empty caches.
        """
        return InferredPullRequests((_Git(self), _GitHub(self)), clock=lambda: self.now)


@dc.dataclass(frozen=True, slots=True)
class _Git:
    """Answer for worktrees from the script."""

    world: World

    async def worktrees(self) -> dict[str, pathlib.Path]:
        """List scripted worktrees.

        Returns
        -------
        dict
            One path for each session.
        """
        return await self.world.worktrees()

    async def read(self, worktree: pathlib.Path) -> Inference | None:
        """Read one scripted upstream.

        Returns
        -------
        Inference or None
            The scripted evidence.
        """
        self.world.checked.append(worktree.name)
        self.world.now += self.world.git_seconds
        return await asyncio.sleep(0, self.world.tracked[worktree.name])


@dc.dataclass(frozen=True, slots=True)
class _GitHub:
    """Answer for branches from the script."""

    world: World

    async def read(self, owner: str, upstreams: cabc.Sequence[Upstream]) -> Answers:
        """Record the question, then answer or fail.

        Returns
        -------
        dict
            Answers for the branches that the script settles.
        """
        await asyncio.sleep(0)
        if not all(each.repository.startswith(f"{owner}/") for each in upstreams):
            pytest.fail("One question covers one owner.")
        self.world.asked.append(list(upstreams))
        if self.world.failure is not None:
            raise self.world.failure
        pulls = self.world.pulls
        return {key: pulls[key] for key in upstreams if key in pulls}
