"""Check the Git and GitHub evidence behind inferred pull requests (#195)."""

import datetime as dt
import json
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - the contract is with real Git repositories.
import typing as typ

import httpx2
import pytest
from test_github_pr_support import make_mock_app_client

from ishiban.github_app_config import GitHubRateLimitError
from ishiban.github_branch_prs import BranchPullRequests
from ishiban.pr_inference import BranchPullRequest, Inference, Upstream, newest
from ishiban.worktree_upstreams import WorktreeUpstreams, lody_data_directory

if typ.TYPE_CHECKING:
    import pathlib

# Ninety seconds before the scripted quota reset.
_NOW = dt.datetime.fromtimestamp(1000, dt.UTC)
_FIX = Upstream("leynos/ishiban", "fix")
_OTHER = Upstream("leynos/ishiban", "other")
_ORIGIN = "https://github.com/Leynos/ishiban.git"


def _git(worktree: pathlib.Path, *args: str) -> None:
    """Run one Git command without the developer's own configuration."""
    subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed arguments in a temporary repository.
        ["git", "-C", str(worktree), *args],  # ruff: ignore[start-process-with-partial-path] - PATH selects the installed Git.
        check=True,
        capture_output=True,
        env={
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        },
    )


@pytest.fixture
def worktree(tmp_path: pathlib.Path) -> pathlib.Path:
    """Create the checkout of session ``s1`` on local branch ``work``.

    Returns
    -------
    pathlib.Path
        A repository with one commit and one GitHub remote.
    """
    path = tmp_path / "repos" / "github---leynos---ishiban" / "worktrees" / "s1"
    path.mkdir(parents=True)
    _git(path, "init", "--initial-branch=work")
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    _git(path, *identity, "commit", "--allow-empty", "--message=one")
    _git(path, "remote", "add", "origin", _ORIGIN)
    return path


def _track(worktree: pathlib.Path, branch: str, remote: str = "origin") -> None:
    """Configure tracking without a fetch, as after the branch's deletion."""
    _git(worktree, "config", "branch.work.remote", remote)
    _git(worktree, "config", "branch.work.merge", f"refs/heads/{branch}")


@pytest.mark.parametrize(
    "url",
    [
        _ORIGIN,
        "https://token@github.com/leynos/ishiban",
        "git@github.com:leynos/ishiban.git",
        "ssh://git@github.com/leynos/ishiban.git",
    ],
)
@pytest.mark.asyncio
async def test_git_names_the_tracked_repository_and_branch(
    worktree: pathlib.Path, url: str
) -> None:
    """The upstream's own name counts, not the local branch's."""
    _git(worktree, "remote", "set-url", "origin", url)
    _track(worktree, "fix")
    evidence = WorktreeUpstreams(worktree.parents[3])
    here = await evidence.worktrees()
    assert here == {"s1": worktree}, "Find the session's worktree."
    assert await evidence.read(here["s1"]) == Inference(_FIX, is_confirmed=False), (
        "Report the tracked branch, which GitHub has yet to answer for."
    )


@pytest.mark.asyncio
async def test_a_local_branch_alone_is_a_confirmed_absence(
    worktree: pathlib.Path,
) -> None:
    """No upstream, a local upstream, another host and a detached HEAD all fail."""
    evidence = WorktreeUpstreams(worktree.parents[3])
    assert await evidence.read(worktree) == Inference(None), "Nothing is tracked."
    _track(worktree, "main", remote=".")
    assert await evidence.read(worktree) == Inference(None), "Nor is a remote branch."
    _git(worktree, "remote", "add", "other", "https://example.invalid/leynos/ishiban")
    _track(worktree, "fix", remote="other")
    assert await evidence.read(worktree) == Inference(None), "Not a GitHub branch."
    _track(worktree, "fix")
    _git(worktree, "checkout", "--detach")
    assert await evidence.read(worktree) == Inference(None), "No branch is checked out."


@pytest.mark.asyncio
async def test_unreadable_evidence_is_unknown(
    worktree: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """A failure is not a confirmed absence."""
    evidence = WorktreeUpstreams(tmp_path)
    assert await evidence.read(worktree) is not None, "The worktree is readable."
    missing = WorktreeUpstreams(tmp_path, str(tmp_path / "no-git"))
    assert await missing.read(worktree) is None, "A missing Git cannot answer."
    (worktree / ".git" / "HEAD").write_text("damaged", encoding="utf-8")
    assert await evidence.read(worktree) is None, "Nor can Git without a HEAD."
    nowhere = WorktreeUpstreams(tmp_path / "elsewhere")
    assert await nowhere.worktrees() == {}, "Sessions can run on other machines."


def test_the_data_directory_follows_lody(tmp_path: pathlib.Path) -> None:
    """Lody's own override applies here too."""
    assert lody_data_directory({}, tmp_path) == tmp_path / ".lody", "Use the default."
    chosen = lody_data_directory({"LODY_DATA_DIR": str(tmp_path / "x")}, tmp_path)
    assert chosen == tmp_path / "x", "Use the override."


def _pull(
    number: int, created: str = "2026-01-01T00:00:00Z", **changes: object
) -> dict[str, object]:
    """Describe one pull request from ``leynos/ishiban:fix``.

    Returns
    -------
    dict
        A GraphQL node, with ``changes`` applied.
    """
    return {
        "url": f"https://github.com/leynos/ishiban/pull/{number}",
        "number": number,
        "createdAt": created,
        "state": "MERGED",
        "isDraft": False,
        "headRefName": "fix",
        "headRepository": {"nameWithOwner": "Leynos/ishiban"},
    } | changes


def _list(*nodes: object, more: bool = False) -> dict[str, object]:
    """Wrap nodes as one page.

    Returns
    -------
    dict
        A GraphQL connection.
    """
    return {"nodes": list(nodes), "pageInfo": {"hasNextPage": more}}


def _repository(
    own: dict[str, object], parent: dict[str, object] | None = None
) -> dict[str, object]:
    """Describe the tracked repository and, for a fork, its parent.

    Returns
    -------
    dict
        One GraphQL repository.
    """
    return {
        "nameWithOwner": "Leynos/ishiban",
        "defaultBranchRef": {"name": "main"},
        "pullRequests": own,
        "parent": None if parent is None else {"pullRequests": parent},
    }


async def _ask(repository: object, upstream: Upstream) -> dict[Upstream, object]:
    """Send one branch to a scripted GitHub.

    Returns
    -------
    dict
        Whatever the response settled.
    """
    answers, _sent = await _exchange({"r0": repository}, upstream)
    return answers


async def _exchange(
    data: object, *upstreams: Upstream, errors: object = None
) -> tuple[dict[Upstream, object], dict[str, typ.Any]]:
    """Send one query and keep what GitHub received.

    Returns
    -------
    tuple
        The settled answers, and the query with its variables.
    """
    sent: list[dict[str, typ.Any]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        """Record the request and return the scripted aliases.

        Returns
        -------
        httpx2.Response
            One GraphQL payload.
        """
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={"data": data, "errors": errors})

    client = make_mock_app_client(("leynos",), answer)
    try:
        answers = await BranchPullRequests(client).read("leynos", upstreams)
    finally:
        await client.close()
    assert len(sent) == 1, "One query covers every branch."
    return dict(answers), sent[0]


@pytest.mark.asyncio
async def test_each_branch_keeps_its_own_answer() -> None:
    """Names travel as variables, so they cannot change the query."""
    hostile = Upstream("leynos/other", 'x"){viewer{login}}#')
    other = {"nameWithOwner": "leynos/other"}
    found = _pull(4, headRefName=hostile.branch, headRepository=other)
    pulls: dict[str, object] = {
        "r0": _repository(_list(_pull(3))),
        "r1": _repository(_list(found)) | other,
    }
    answers, sent = await _exchange(pulls, _FIX, hostile)
    numbers = {
        key.branch: answer.number
        for key, answer in answers.items()
        if isinstance(answer, BranchPullRequest)
    }
    assert numbers == {"fix": 3, hostile.branch: 4}, "Do not mix up the aliases."
    query, variables = sent["query"], sent["variables"]
    assert "viewer" not in query, "Branch text stays out of the query."
    for index, upstream in enumerate((_FIX, hostile)):
        bound = [variables[f"{key}{index}"] for key in "onb"]
        assert bound == [*upstream.repository.split("/"), upstream.branch], "Bind it."
        assert query.count(f"headRefName:$b{index},") == 2, (
            "Ask the repository and its parent about this branch."
        )


@pytest.mark.parametrize(
    ("repository", "number"),
    [
        pytest.param(
            _repository(
                _list(
                    _pull(9, "2026-03-01T00:00:00Z", state="CLOSED"),
                    _pull(5, "2026-01-01T00:00:00Z", state="OPEN"),
                )
            ),
            9,
            id="latest-creation-wins-in-any-state",
        ),
        pytest.param(_repository(_list(_pull(5), _pull(7))), 7, id="tie-break"),
        pytest.param(
            _repository(
                _list(),
                _list(
                    _pull(4, headRepository={"nameWithOwner": "other/ishiban"}),
                    _pull(3, headRepository=None),
                    _pull(2),
                ),
            ),
            2,
            id="fork-pull-request-in-the-parent",
        ),
    ],
)
@pytest.mark.asyncio
async def test_the_newest_exact_match_is_chosen(
    repository: dict[str, object], number: int
) -> None:
    """Match the source repository and branch, then order by creation."""
    found = (await _ask(repository, _FIX))[_FIX]
    assert isinstance(found, BranchPullRequest), "One pull request matches."
    assert found.number == number, "Choose by creation time, then number."


@pytest.mark.parametrize(
    ("state", "is_draft", "status"),
    [
        ("OPEN", False, "open"),
        ("OPEN", True, "draft"),
        ("CLOSED", True, "closed"),
        ("MERGED", False, "merged"),
    ],
)
@pytest.mark.asyncio
async def test_the_response_sets_the_status(
    state: str, status: str, *, is_draft: bool
) -> None:
    """Report the lifecycle, even when older pull requests need another page."""
    page = _list(_pull(1, state=state, isDraft=is_draft), more=True)
    found = (await _ask(_repository(page), _FIX))[_FIX]
    assert isinstance(found, BranchPullRequest), "The newest match is on this page."
    assert found.status == status, "Only an open pull request can be a draft."


@pytest.mark.parametrize(
    "node",
    [
        _pull(1, headRefName="other", baseRefName="fix"),
        _pull(1, headRepository={"nameWithOwner": "other/ishiban"}),
        _pull(1, headRefName="FIX"),
    ],
)
@pytest.mark.asyncio
async def test_other_branches_are_a_confirmed_absence(node: dict[str, object]) -> None:
    """A target, an unrelated repository and another case do not match."""
    answers = await _ask(_repository(_list(node)), _FIX)
    assert answers == {_FIX: None}, "GitHub answered, and nothing matches."


@pytest.mark.parametrize(
    "repository",
    [
        None,
        {},
        _repository(_list(_pull(1, headRefName="other"), more=True)),
        _repository(_list(_pull(1, url="https://example.invalid/1"))),
        _repository(_list(_pull(1, url="x:https://github.com/a/b/pull/1"))),
        _repository(_list(), {"nodes": None}),
    ],
)
@pytest.mark.asyncio
async def test_an_incomplete_response_is_not_an_absence(repository: object) -> None:
    """Hidden repositories, long lists and malformed data give no answer."""
    assert await _ask(repository, _FIX) == {}, "Say nothing about the branch."
    answers, _sent = await _exchange([repository], _FIX)
    assert answers == {}, "A list instead of named answers says nothing either."


@pytest.mark.parametrize(
    ("error", "settled"),
    [
        ({"type": "FORBIDDEN", "path": ["r0", "parent"]}, {_OTHER: None}),
        ({"message": "Something went wrong"}, {}),
    ],
)
@pytest.mark.asyncio
async def test_a_partial_failure_is_not_an_absence(
    error: dict[str, object], settled: dict[Upstream, None]
) -> None:
    """A hidden parent looks like no parent, so only the error tells them apart."""
    aliases: dict[str, object] = dict.fromkeys(("r0", "r1"), _repository(_list()))
    answers, _sent = await _exchange(aliases, _FIX, _OTHER, errors=[error])
    assert answers == settled, "Keep only the answers that the error spares."


@pytest.mark.asyncio
async def test_the_default_branch_implies_no_pull_request() -> None:
    """A worktree that tracks ``main`` has not published its own branch."""
    main = Upstream("leynos/ishiban", "main")
    answers = await _ask(_repository(_list(_pull(1, headRefName="main"))), main)
    assert answers == {main: None}, "Do not adopt a pull request from main."


@pytest.mark.asyncio
async def test_a_refused_query_raises() -> None:
    """A rate limit reaches the caller, which must pause."""

    def refuse(_request: httpx2.Request) -> httpx2.Response:
        """Report an exhausted quota inside a successful response.

        Returns
        -------
        httpx2.Response
            GitHub's GraphQL refusal.
        """
        return httpx2.Response(
            200,
            json={"errors": [{"type": "RATE_LIMITED"}]},
            headers={"x-ratelimit-reset": "1090"},
        )

    client = make_mock_app_client(("leynos",), refuse)
    try:
        with pytest.raises(GitHubRateLimitError) as refused:
            await BranchPullRequests(client, lambda: _NOW).read("leynos", [_FIX])
    finally:
        await client.close()
    assert refused.value.retry_after_seconds == 90, "Wait until the reset."


def test_status_and_order_come_from_the_facts() -> None:
    """Ordering is total, so the same facts always give the same answer."""
    pulls = [
        BranchPullRequest("2026-01-01T00:00:00Z", number, f"u{number}", "open")
        for number in (2, 3, 1)
    ]
    assert newest(pulls) == newest(reversed(pulls)) == pulls[1], "Highest number wins."
