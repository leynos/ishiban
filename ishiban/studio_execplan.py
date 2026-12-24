"""Resolve one task's ExecPlan on a matching branch, then on main."""

import asyncio
import logging
import re
import typing as typ

import msgspec

from ishiban.github_app_config import GitHubAppError
from ishiban.studio_responses import StudioResponse
from ishiban.studio_roadmap_results import failure_category

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_http import GitHubRateLimitSnapshot
    from ishiban.github_app_transport import GitHubAppTransport

LOGGER = logging.getLogger(__name__)

# Mapsplice numbers each component with a u32, which has up to ten digits.
TASK_NUMBER = re.compile(r"[0-9]{1,10}(?:\.[0-9]{1,10}){2,6}")
# The lookahead keeps each component whole: "1-2-3rd" identifies 1.2, not 1.2.3.
_IDENTIFIER = re.compile(r"[0-9]+(?:[-.][0-9]+)*(?=-|\Z)")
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


def _matches(name: str, number: str) -> bool:
    """Match the whole leading task identifier, not merely a prefix of it.

    For example, ``1-2-3-fix`` identifies 1.2.3, while ``1-2-3-4-plan``
    identifies its subtask 1.2.3.4.

    Returns
    -------
    bool
        Whether the final path component identifies this task.
    """
    base = name.rsplit("/", 1)[-1].removeprefix("roadmap-").removesuffix(".md")
    found = _IDENTIFIER.match(base)
    return found is not None and re.split(r"[-.]", found[0]) == number.split(".")


def _candidates(repo: _Repository, number: str) -> list[_Ref]:
    """Prefer matching task branches and always reserve a slot for main.

    Returns
    -------
    list
        Up to three distinct task branches followed by main when present.

    Raises
    ------
    ValueError
        If branch discovery is incomplete.
    """
    if repo.dashed is None or repo.dotted is None:
        raise ValueError
    matches = {
        ref.name: ref
        for ref in (*repo.dashed.nodes, *repo.dotted.nodes)
        if _matches(ref.name, number)
    }
    refs = [matches[name] for name in sorted(matches)[:3]]
    if repo.main and repo.main.name == "main":
        refs.append(repo.main)
    return refs


def _plan_filename(tree: _Tree | None, number: str) -> str | None:
    """Find the first Markdown file for a task in one plan directory.

    Returns
    -------
    str or None
        For example ``1-2-3-fix.md``, or None without a directory or a match.
    """
    entries = () if tree is None else tree.entries
    names = (entry.name for entry in entries if entry.type == "blob")
    return next(
        (name for name in names if name.endswith(".md") and _matches(name, number)),
        None,
    )


class ExecPlans:
    """Read only the plan directory for a workspace-authorized repository."""

    def __init__(
        self,
        record_quota: cabc.Callable[[GitHubRateLimitSnapshot], cabc.Awaitable[None]],
        transport: GitHubAppTransport,
        repository: str,
    ) -> None:
        """Bind one repository and the writer of the quota that its reads spend."""
        self.record_quota = record_quota
        self.transport = transport
        self.repository = repository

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
        """
        owner, name = self.repository.split("/")
        result = await self.transport.execute_graphql(
            owner, query, variables={"owner": owner, "name": name, **values}
        )
        await self.record_quota(result.rate_limit)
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
        for ref in _candidates(repo, number):
            tree = await self._query(
                _TREE, expression=f"{ref.target.oid}:docs/execplans"
            )
            filename = _plan_filename(tree.object, number)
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
            LOGGER.warning(
                "Studio plan lookup unavailable category=%s", failure_category(error)
            )
            return StudioResponse({}, "unavailable")
        outcome = "absent" if plan is None else "found"
        LOGGER.debug("Studio plan lookup outcome=%s", outcome)
        return StudioResponse({
            "workspaceId": workspace,
            "repository": self.repository,
            "number": number,
            "plan": plan,
        })
