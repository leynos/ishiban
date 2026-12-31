"""Associate sessions with their upstream branch's pull request (#195)."""

import asyncio
import dataclasses as dc
import pathlib
import typing as typ

import httpx2
import pytest

from ishiban import inferred_pull_requests as inferred
from ishiban.api import create_app
from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import PullRequest
from ishiban.github_app_config import GitHubHTTPError, GitHubRateLimitError
from ishiban.inferred_pull_requests import InferredPullRequests
from ishiban.observation import CataloguePage, DiscoveredSession, PullRequestSummary
from ishiban.pr_inference import BranchPullRequest, Inference, Upstream
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import opened_store

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_branch_prs import Answers
    from ishiban.storage import Store

_FIX = Upstream("leynos/ishiban", "fix")
_OTHER = Upstream("leynos/ishiban", "other")
_URL = "https://github.com/leynos/ishiban/pull/"


def _pull(number: int, status: str = "open") -> BranchPullRequest:
    """Describe one pull request.

    Returns
    -------
    BranchPullRequest
        Its number also orders its creation time.
    """
    return BranchPullRequest(f"2026-01-{number:02}", number, f"{_URL}{number}", status)


@dc.dataclass(slots=True)
class _World:
    """Script Git, GitHub and time for one collector."""

    now: float = 1000.0
    tracked: dict[str, Inference | None] = dc.field(default_factory=dict)
    pulls: Answers = dc.field(default_factory=dict)
    failure: Exception | None = None
    asked: list[list[Upstream]] = dc.field(default_factory=list)
    checked: list[str] = dc.field(default_factory=list)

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

    world: _World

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
        return await asyncio.sleep(0, self.world.tracked[worktree.name])


@dc.dataclass(frozen=True, slots=True)
class _GitHub:
    """Answer for branches from the script."""

    world: _World

    async def read(self, owner: str, upstreams: cabc.Sequence[Upstream]) -> Answers:
        """Record the question, then answer or fail.

        Returns
        -------
        dict
            Answers for the branches that the script settles.
        """
        await asyncio.sleep(0)
        assert all(each.repository.startswith(f"{owner}/") for each in upstreams), (
            "One question covers one owner."
        )
        self.world.asked.append(list(upstreams))
        if self.world.failure is not None:
            raise self.world.failure
        pulls = self.world.pulls
        return {key: pulls[key] for key in upstreams if key in pulls}


def _page(*sessions: DiscoveredSession) -> CataloguePage:
    """Build one complete catalogue.

    Returns
    -------
    CataloguePage
        The sessions in workspace ``w1``.
    """
    return CataloguePage(workspace_id="w1", sessions=list(sessions))


def _session(session_id: str = "s1", *urls: str) -> DiscoveredSession:
    """Build one session with Lody's own associations.

    Returns
    -------
    DiscoveredSession
        A session whose branch name proves nothing by itself.
    """
    links = [PullRequestSummary(url=url, status="open") for url in urls]
    return DiscoveredSession(id=session_id, branch_name="fix", pull_requests=links)


async def _links(
    service: InferredPullRequests, *sessions: DiscoveredSession
) -> list[list[tuple[str, str | None]]]:
    """Fill one catalogue and reduce it to its links.

    Returns
    -------
    list
        A URL and upstream for each link of each session.
    """
    page = await service.fill(_page(*sessions))
    return [
        [(link.url, link.inferred_from) for link in session.pull_requests]
        for session in page.sessions
    ]


@pytest.mark.asyncio
async def test_only_unassociated_sessions_with_an_upstream_are_filled() -> None:
    """Sessions that share a branch share one question."""
    world = _World(pulls={_FIX: _pull(3)})
    for key in ("explicit", "s1", "s2"):
        world.track(key, _FIX)
    world.track("local", None)
    links = await _links(
        world.service(),
        _session("explicit", f"{_URL}1"),
        _session("s1"),
        _session("s2"),
        _session("local"),
        _session("elsewhere"),
    )
    inferred_link = [(f"{_URL}3", "leynos/ishiban:fix")]
    assert links == [[(f"{_URL}1", None)], inferred_link, inferred_link, [], []], (
        "Lody's link wins, and a branch name alone implies nothing."
    )
    assert world.asked == [[_FIX]], "Ask once for both sessions."
    assert "explicit" not in world.checked, "Do not read evidence that is not needed."


@pytest.mark.asyncio
async def test_answers_and_absences_are_cached() -> None:
    """Ask again only after the interval, and less often for archived work."""
    world = _World(pulls={_FIX: None, _OTHER: None})
    world.track("s1", _FIX)
    world.track("old", _OTHER)
    service = world.service()
    archived = dc.replace(_session("old"), is_archived=True)
    for _ in range(3):
        assert await _links(service, _session(), archived) == [[], []], "None exists."
    assert len(world.asked) == 1, "Keep the absence."
    world.pulls[_FIX] = _pull(4)
    world.now += inferred.ANSWER_SECONDS
    links = await _links(service, _session(), archived)
    assert links[0] == [(f"{_URL}4", _FIX.label)], "Notice a new pull request."
    assert world.asked[1:] == [[_FIX]], "Archived work can wait a day."


@pytest.mark.asyncio
async def test_a_failure_keeps_the_link_and_an_absence_removes_it() -> None:
    """GitHub's silence is not evidence that the pull request is gone."""
    world = _World(pulls={_FIX: _pull(3)})
    world.track("s1", _FIX)
    service = world.service()
    found = [[(f"{_URL}3", _FIX.label)]]
    assert await _links(service, _session()) == found, "Start with a link."
    world.failure = GitHubHTTPError("down")
    world.now += inferred.ANSWER_SECONDS
    assert await _links(service, _session()) == found, "Keep it through an outage."
    assert len(world.asked) == 2, "The refresh was attempted."
    world.failure, world.pulls[_FIX] = None, None
    world.now += inferred.ANSWER_SECONDS
    assert await _links(service, _session()) == [[]], "Believe a confirmed absence."


@pytest.mark.parametrize(
    ("asked", "pause"),
    [
        pytest.param(600, 600, id="github-says"),
        pytest.param(None, inferred.RATE_LIMIT_SECONDS, id="no-delay"),
        pytest.param(-30, inferred.MIN_PAUSE_SECONDS, id="fast-local-clock"),
    ],
)
@pytest.mark.asyncio
async def test_a_rate_limit_pauses_every_question(
    asked: int | None, pause: float
) -> None:
    """Respect the delay that GitHub asks for, and never retry at once."""
    world = _World(failure=GitHubRateLimitError("slow", retry_after_seconds=asked))
    world.track("s1", _FIX)
    world.track("s2", Upstream("another/repository", "fix"))
    service, sessions = world.service(), (_session(), _session("s2"))
    await _links(service, *sessions)
    assert len(world.asked) == 1, "Do not send the other owner's query."
    world.now += pause - 1
    await _links(service, *sessions)
    assert len(world.asked) == 1, "Ask nothing during the pause."
    world.now += 1
    await _links(service, *sessions)
    assert len(world.asked) == 2, "Then ask again."


@pytest.mark.asyncio
async def test_a_changed_upstream_drops_the_old_link() -> None:
    """The old link goes even before GitHub answers for the new branch."""
    world = _World(pulls={_FIX: _pull(3)})
    world.track("s1", _FIX)
    service = world.service()
    await _links(service, _session())
    world.track("s1", _OTHER)
    assert await _links(service, _session()) == [[]], "It belongs to another branch."


@pytest.mark.asyncio
async def test_every_worktree_gets_a_turn() -> None:
    """More worktrees than one pass can read are read in rotation."""
    world = _World()
    keys = [f"s{index:03}" for index in range(inferred.MAX_WORKTREES + 5)]
    for key in keys:
        world.track(key, None)
    service = world.service()
    await _links(service, *map(_session, keys))
    assert len(world.checked) == inferred.MAX_WORKTREES, "Bound each pass."
    world.now += 300
    await _links(service, *map(_session, keys))
    assert set(world.checked) == set(keys), "The rest come first next time."


@pytest.mark.asyncio
async def test_removed_sessions_are_forgotten() -> None:
    """A long-lived collector keeps links only for the current catalogue."""
    service = InferredPullRequests()
    for key in ("s1", "gone"):
        service.published[key] = PullRequest(
            url=f"{_URL}3", status="open", inferred_from=_FIX.label
        )
    links = await _links(service, _session())
    assert links == [[(f"{_URL}3", _FIX.label)]], "Keep the listed session's link."
    assert list(service.published) == ["s1"], "Forget the removed session."


async def _collect(
    store: Store, service: InferredPullRequests, *sessions: DiscoveredSession
) -> None:
    """Reconcile one catalogue as a newly started collector."""
    collector = Collector.primary(
        store, "leynos", options=CollectorOptions(inferred=service)
    )
    collector.generation = await store.begin_generation()
    await collector.reconcile(_page(*sessions))


@pytest.mark.asyncio
async def test_a_changed_upstream_drops_the_stored_link(
    tmp_path: pathlib.Path,
) -> None:
    """After a restart, newer Git evidence outweighs the journal's inference."""
    world = _World(pulls={_FIX: _pull(3)})
    world.track("s1", _FIX)

    async def stored(store: Store) -> object:
        """Restart the collector and read the published links.

        Returns
        -------
        object
            The links as the board receives them.
        """
        await _collect(store, world.service(), _session())
        sessions = typ.cast(
            "list[dict[str, object]]", (await store.snapshot())["sessions"]
        )
        return sessions[0]["pullRequests"]

    async with opened_store(tmp_path) as store:
        link = await stored(store)
        assert link, "Start with a stored link."
        world.failure = GitHubHTTPError("down")
        assert await stored(store) == link, "The same upstream keeps it."
        world.track("s1", _OTHER)
        assert not await stored(store), "Another upstream contradicts it."


@pytest.mark.asyncio
async def test_board_inspector_and_mcp_agree(tmp_path: pathlib.Path) -> None:
    """The link feeds the stage and survives a restart without GitHub."""
    world = _World(pulls={_FIX: _pull(3, "merged")})
    world.track("s1", _FIX)
    async with (
        opened_store(tmp_path) as store,
        served(create_app(store).with_mcp()) as origin,
        client_at(origin, asyncio.Event()) as client,
        httpx2.AsyncClient(base_url=origin) as web,
    ):

        async def shown() -> dict[str, typ.Any]:
            """Read the session through all four routes.

            Returns
            -------
            dict
                The session that every route agreed on.
            """
            board = (await web.get("/api/v1/snapshot")).json()["sessions"][0]
            detail = (await web.get("/api/v1/session-detail?sessionId=s1")).json()
            tool = await client.call_tool("session_detail", {"sessionId": "s1"})
            snapshot = await client.call_tool("board_snapshot", {})
            assert tool.structuredContent == detail, "Inspector and MCP agree."
            assert snapshot.structuredContent is not None, snapshot.content
            facts = (
                board,
                detail["session"],
                snapshot.structuredContent["sessions"][0],
            )
            links = [each["pullRequests"] for each in facts]
            assert links == [links[0]] * 3, "Every surface shows the same links."
            return board

        await _collect(store, world.service(), _session())
        board = await shown()
        assert board["pullRequests"][0]["inferredFrom"] == _FIX.label, "Say so."
        assert board["primaryPrUrl"] == f"{_URL}3", "It is the primary."
        merged_stage = board["stage"]

        world.failure = GitHubHTTPError("down")
        await _collect(store, world.service(), _session())
        assert (await shown())["primaryPrUrl"] == f"{_URL}3", "Restore it."
        await _collect(store, InferredPullRequests(), _session())
        assert (await shown())["stage"] == merged_stage, "Keep it without GitHub."

        await _collect(store, world.service(), _session("s1", f"{_URL}8"))
        board = await shown()
        assert [pr["url"] for pr in board["pullRequests"]] == [f"{_URL}8"], (
            "Lody's own link replaces the inference."
        )
        assert "inferredFrom" not in board["pullRequests"][0], "It is explicit."
        assert board["stage"] != merged_stage, "The stage follows the new link."
