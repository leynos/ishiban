"""Resolve one task's ExecPlan on a matching branch, then on main."""

import asyncio
import functools
import logging
import typing as typ

import msgspec
from sqlalchemy.exc import SQLAlchemyError

from ishiban.github_app_config import GitHubAppError
from ishiban.github_app_limits import raise_for_graphql_limit
from ishiban.roadmap_plans import plan_branches, plan_filename
from ishiban.studio_responses import StudioResponse
from ishiban.studio_roadmap_results import failure_category

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_http import GitHubRateLimitSnapshot
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.storage.remote_cache_clock import CacheClock

LOGGER = logging.getLogger(__name__)

_REFS = """
query PlanBranches($owner:String!, $name:String!, $slug:String!, $number:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    dashed:refs(refPrefix:"refs/heads/",first:20,query:$slug) { nodes { ...PlanRef } }
    dotted:refs(refPrefix:"refs/heads/",first:20,query:$number) { nodes { ...PlanRef } }
    main:ref(qualifiedName:"refs/heads/main") { ...PlanRef }
  }
  rateLimit { remaining resetAt cost }
}
fragment PlanRef on Ref { name target { oid } }
"""
_TREE = """
query PlanDirectory($owner:String!, $name:String!, $expression:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object(expression:$expression) { ... on Tree { entries { name type } } }
  }
  rateLimit { remaining resetAt cost }
}
"""


class _Target(msgspec.Struct):
    """A verified revision used for both the listing and the viewer link."""

    oid: typ.Annotated[str, msgspec.Meta(pattern="^[0-9a-f]{40}$")]


class _Ref(msgspec.Struct):
    """One branch and the target observed during discovery."""

    name: str
    target: _Target


class _Refs(msgspec.Struct):
    """A bounded set of branch candidates."""

    nodes: list[_Ref]


class _Entry(msgspec.Struct):
    """A direct child of the plan directory."""

    name: str
    type: str


class _Tree(msgspec.Struct):
    """The directory listing without file contents."""

    entries: list[_Entry]


class _Repository(msgspec.Struct, rename="camel"):
    """Allow only the fields returned by the two fixed operations."""

    name_with_owner: str
    dashed: _Refs | None = None
    dotted: _Refs | None = None
    main: _Ref | None = None
    object: _Tree | None = None


class _Data(msgspec.Struct):
    """Require repository identity on every response."""

    repository: _Repository


class _Frame(msgspec.Struct):
    """Reject GraphQL errors even on HTTP success."""

    data: _Data
    errors: list[object] | None = None


def _heads(repo: _Repository, number: str) -> list[_Ref]:
    """Resolve the branches to search to the heads that GitHub reported.

    Returns
    -------
    list
        One head for each branch that ``plan_branches`` selects.

    Raises
    ------
    ValueError
        If branch discovery is incomplete.
    """
    if repo.dashed is None or repo.dotted is None:
        raise ValueError
    heads = {ref.name: ref for ref in (*repo.dashed.nodes, *repo.dotted.nodes)}
    main = repo.main if repo.main and repo.main.name == "main" else None
    if main is not None:
        heads["main"] = main
    names = plan_branches(heads, number, has_main=main is not None)
    return [heads[name] for name in names]


def _filenames(tree: _Tree | None) -> list[str]:
    """List the regular files of one plan directory.

    Returns
    -------
    list
        Direct children in GitHub's order; none without a directory.
    """
    entries = () if tree is None else tree.entries
    return [entry.name for entry in entries if entry.type == "blob"]


def reports_failed_storage[**P](
    lookup: cabc.Callable[P, cabc.Awaitable[StudioResponse]],
) -> cabc.Callable[P, cabc.Coroutine[object, object, StudioResponse]]:
    """Answer ``unavailable`` when storage fails anywhere in a plan lookup.

    For example, a locked cache can fail the access check, or the quota write
    after GitHub has answered. Apply it outside ``recovers_cache``, which must
    see a damaged file first.

    Returns
    -------
    collections.abc.Callable
        The lookup, which no longer raises storage errors.
    """

    @functools.wraps(lookup)
    async def _lookup(*args: P.args, **kwargs: P.kwargs) -> StudioResponse:
        """Look up the plan, and log only the category of a storage failure.

        Returns
        -------
        StudioResponse
            The lookup's own response, or ``unavailable``.
        """
        try:
            return await lookup(*args, **kwargs)
        except SQLAlchemyError, OSError:
            # The lookup handles GitHub's own failures, so this one is storage.
            return _unavailable("storage")

    return _lookup


def _unavailable(category: str) -> StudioResponse:
    """Record why a lookup failed without disclosing its detail.

    Returns
    -------
    StudioResponse
        A result that the browser may retry.
    """
    LOGGER.warning("Studio plan lookup unavailable category=%s", category)
    return StudioResponse({}, "unavailable")


class ExecPlans:
    """Read only the plan directory for a workspace-authorized repository."""

    def __init__(
        self,
        record_quota: cabc.Callable[[GitHubRateLimitSnapshot], cabc.Awaitable[None]],
        transport: GitHubAppTransport,
        repository: str,
        clock: CacheClock,
    ) -> None:
        """Bind one repository and the writer of the quota that its reads spend."""
        self.record_quota = record_quota
        self.transport = transport
        self.repository = repository
        self.clock = clock

    async def _query(self, query: str, **values: str) -> _Repository:
        """Verify each response belongs to the requested repository.

        Returns
        -------
        _Repository
            Typed branch or directory evidence.

        Raises
        ------
        ValueError
            If GitHub returned partial or foreign data.
        OSError
            If storage timed out. A ``TimeoutError`` would read as the lookup's
            own deadline, which instead cancels a write that is still waiting.
        """
        owner, name = self.repository.split("/")
        result = await self.transport.execute_graphql(
            owner, query, variables={"owner": owner, "name": name, **values}
        )
        try:
            await self.record_quota(result.rate_limit)
        except TimeoutError as error:
            message = "The quota was not stored in time."
            raise OSError(message) from error
        raise_for_graphql_limit(result, self.clock.read())
        frame = msgspec.json.decode(result.body, type=_Frame)
        repo = frame.data.repository
        # GitHub keeps the owner's spelling; the Studio's name is lower case.
        if frame.errors or repo.name_with_owner.lower() != self.repository:
            raise ValueError
        return repo

    async def _find(self, number: str) -> dict[str, str] | None:
        """Search branch snapshots, for example docs/execplans/1-2-3-fix.md.

        Returns
        -------
        dict or None
            Immutable path evidence, or no matching plan.
        """
        repo = await self._query(_REFS, number=number, slug=number.replace(".", "-"))
        for ref in _heads(repo, number):
            tree = await self._query(
                _TREE, expression=f"{ref.target.oid}:docs/execplans"
            )
            filename = plan_filename(_filenames(tree.object), number)
            if filename is not None:
                return {
                    "commitOid": ref.target.oid,
                    "filename": filename,
                    "branch": ref.name,
                }
        return None

    async def ask_github(self, workspace: str, number: str) -> StudioResponse:
        """Ask GitHub for a validated task's plan under one overall deadline.

        This is not a cache read: it sends GraphQL requests, and it records the
        remaining quota after each answer.

        Returns
        -------
        StudioResponse
            A scoped response with a nullable plan or a redacted failure.
        """
        try:
            async with asyncio.timeout(12):
                plan = await self._find(number)
        except (GitHubAppError, TimeoutError, ValueError, msgspec.DecodeError) as error:
            return _unavailable(failure_category(error))
        outcome = "absent" if plan is None else "found"
        LOGGER.debug("Studio plan lookup outcome=%s", outcome)
        return StudioResponse({
            "workspaceId": workspace,
            "repository": self.repository,
            "number": number,
            "plan": plan,
        })
