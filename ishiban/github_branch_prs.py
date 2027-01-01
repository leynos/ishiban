"""Find the newest pull request from each of several GitHub branches.

One query names the head repository and its parent, because a pull request from
a fork belongs to the parent. Every result is checked against the exact head
repository and branch. A repository that GitHub does not show, or a list that
ends before a match, gives no answer instead of an absence.
"""

import dataclasses as dc
import datetime as dt
import functools
import json
import typing as typ

import msgspec as ms

from ishiban.github_app_limits import raise_for_graphql_limit
from ishiban.pr_identity import PR_URL
from ishiban.pr_inference import BranchPullRequest, Upstream, newest

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_http import GitHubGraphQLResponse

BRANCHES_PER_QUERY = 20
_PAGE = 20
_FRAGMENT = (
    "fragment found on PullRequestConnection{pageInfo{hasNextPage} nodes{url number "
    "createdAt state isDraft headRefName headRepository{nameWithOwner}}} "
)

# GitHub states reset times as wall-clock seconds.
_UTC_NOW = functools.partial(dt.datetime.now, dt.UTC)

type Answers = dict[Upstream, BranchPullRequest | None]


class GraphQLClient(typ.Protocol):
    """Name the one method of the GitHub App client that this module uses."""

    async def execute_graphql(
        self,
        owner: str,
        query: str,
        *,
        variables: cabc.Mapping[str, object] | None = None,
    ) -> GitHubGraphQLResponse:
        """Run one bounded query with the owner's installation."""
        ...


class _UnansweredError(Exception):
    """GitHub's response does not settle this branch."""


class _Named(ms.Struct, rename="camel"):
    """A source repository."""

    name_with_owner: str


class _Branch(ms.Struct):
    """A branch name."""

    name: str


class _PageInfo(ms.Struct, rename="camel"):
    """Whether the list continues."""

    has_next_page: bool


class _Node(ms.Struct, rename="camel"):
    """One pull request, whose source repository can since have been deleted."""

    number: int
    url: typ.Annotated[str, ms.Meta(pattern=f"^{PR_URL.pattern}")]
    created_at: str
    state: str
    is_draft: bool
    head_ref_name: str
    head_repository: _Named | None

    @property
    def head(self) -> tuple[str, str] | None:
        """Name the source, not the target, for example ``("o/r", "fix")``.

        Returns
        -------
        tuple or None
            None when GitHub no longer reports the source repository.
        """
        if self.head_repository is None:
            return None
        return self.head_repository.name_with_owner, self.head_ref_name

    def request(self) -> BranchPullRequest:
        """Translate the pull request.

        Returns
        -------
        BranchPullRequest
            Only an open pull request can be a draft.
        """
        status = self.state.lower()
        if self.is_draft and status == "open":
            status = "draft"
        return BranchPullRequest(self.created_at, self.number, self.url, status)


class _Page(ms.Struct, rename="camel"):
    """One list of pull requests, newest first."""

    nodes: list[_Node]
    page_info: _PageInfo


class _Parent(ms.Struct, rename="camel"):
    """The repository that a fork belongs to."""

    pull_requests: _Page


class _Repository(ms.Struct, rename="camel"):
    """The tracked repository. Every field is required, so a gap is no answer."""

    name_with_owner: str
    default_branch_ref: _Branch | None
    pull_requests: _Page
    parent: _Parent | None


@dc.dataclass(frozen=True, slots=True)
class BranchPullRequests:
    """Read branches of one repository owner through the GitHub App."""

    client: GraphQLClient
    now: cabc.Callable[[], dt.datetime] = _UTC_NOW

    async def read(self, owner: str, upstreams: cabc.Sequence[Upstream]) -> Answers:
        """Ask once about at most ``BRANCHES_PER_QUERY`` branches.

        Returns
        -------
        dict
            A pull request, or None for a confirmed absence. A branch that
            GitHub did not settle is missing.
        """
        query, variables = _query(upstreams)
        response = await self.client.execute_graphql(owner, query, variables=variables)
        raise_for_graphql_limit(response, self.now())
        payload = json.loads(response.body)
        match payload:
            case {"data": dict() as data}:
                failed = _failed_aliases(payload.get("errors"))
            case _:
                return {}
        answers: Answers = {}
        for index, upstream in enumerate(upstreams):
            alias = f"r{index}"
            if not failed.isdisjoint({alias, None}):
                continue
            try:
                answers[upstream] = _answer(data.get(alias), upstream.branch)
            except _UnansweredError, ms.ValidationError:
                continue
        return answers


def _failed_aliases(errors: object) -> set[object]:
    """Find what GitHub could not resolve, for example ``{"r0"}``.

    A field that failed is null, which can look like a confirmed absence.

    Returns
    -------
    set
        Aliases with an error. None means that an error covers every branch.
    """
    failed: set[object] = set()
    for error in errors if isinstance(errors, list) else ():
        path = error.get("path") if isinstance(error, dict) else None
        failed.add(path[0] if isinstance(path, list) and path else None)
    return failed


def _query(upstreams: cabc.Sequence[Upstream]) -> tuple[str, dict[str, str]]:
    """Build one query that carries every name as a variable.

    Returns
    -------
    tuple
        The query text and its variables.
    """
    variables: dict[str, str] = {}
    fields: list[str] = []
    for index, upstream in enumerate(upstreams):
        owner, _, name = upstream.repository.partition("/")
        variables |= {
            f"o{index}": owner,
            f"n{index}": name,
            f"b{index}": upstream.branch,
        }
        pulls = (
            f"pullRequests(headRefName:$b{index},first:{_PAGE},"
            "orderBy:{field:CREATED_AT,direction:DESC}){...found}"
        )
        fields.append(
            f"r{index}:repository(owner:$o{index},name:$n{index})"
            f"{{nameWithOwner defaultBranchRef{{name}} {pulls} parent{{{pulls}}}}}"
        )
    declared = ",".join(f"${name}:String!" for name in variables)
    return f"{_FRAGMENT}query({declared}){{{' '.join(fields)}}}", variables


def _answer(raw: object, branch: str) -> BranchPullRequest | None:
    """Settle one branch from its repository and that repository's parent.

    Returns
    -------
    BranchPullRequest or None
        None for a confirmed absence. The default branch always gives None,
        because work that tracks it has no branch of its own.
    """
    repository = ms.convert(raw, _Repository)
    if repository.default_branch_ref == _Branch(branch):
        return None
    head = (repository.name_with_owner, branch)
    found = [_newest_from(repository.pull_requests, head)]
    if repository.parent is not None:
        found.append(_newest_from(repository.parent.pull_requests, head))
    return newest(request for request in found if request is not None)


def _newest_from(page: _Page, head: tuple[str, str]) -> BranchPullRequest | None:
    """Choose the newest match in one repository's list, which is newest first.

    Returns
    -------
    BranchPullRequest or None
        None when the complete list has no match.

    Raises
    ------
    _UnansweredError
        If the list continues past a page without a match.
    """
    match = newest(node.request() for node in page.nodes if node.head == head)
    if match is None and page.page_info.has_next_page:
        raise _UnansweredError
    return match
