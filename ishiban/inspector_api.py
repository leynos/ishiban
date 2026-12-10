"""Read inspector metadata lazily without exposing configuration secrets.

For example, the inspector may resolve a configuration display name while the
Lody CLI session identity remains available immediately from its projection.
"""

import asyncio
import logging
import typing as typ

import falcon
import msgspec
from sqlalchemy.exc import OperationalError

from ishiban.domain import PullRequest
from ishiban.session_identity import is_safe_session_id

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.pull_request_details import PullRequestTitles
    from ishiban.session_agent import SessionAgentDetails
    from ishiban.storage import Store

LOGGER = logging.getLogger(__name__)


def requested_session_id(req: asgi.Request, session_id: str | None) -> str:
    """Resolve a path identity or require one bounded raw query identity.

    For example, ``?sessionId=..`` reaches the same inspector reader as a
    normal path ID without browser URL path normalization.

    Returns
    -------
    str
        The exact raw ID requested by this inspector or detail read.

    Raises
    ------
    falcon.HTTPBadRequest
        If a query request omits or exceeds the accepted ID contract.
    """
    if session_id is not None:
        return session_id
    query_id = req.get_param("sessionId")
    if query_id is None or not is_safe_session_id(query_id):
        raise falcon.HTTPBadRequest(
            description="A bounded sessionId query parameter is required."
        )
    return query_id


async def _existing_session(store: Store, session_id: str) -> dict[str, object]:
    """Load one current inspector session or reject an absent identity.

    For example, a missing child tab never triggers a Lody or GitHub read.

    Returns
    -------
    dict[str, object]
        The current session projection from this workspace.

    Raises
    ------
    falcon.HTTPNotFound
        If no projection exists for the requested session.
    """
    projection = await store.session_projection(session_id)
    if projection is None:
        raise falcon.HTTPNotFound
    return projection


def _set_scoped_detail(
    resp: asgi.Response,
    identity: tuple[str, str],
    field: str,
    value: object,
) -> None:
    """Scope one inspector-only value to its current workspace and session.

    For example, agent labels and PR titles use the same identity envelope,
    while their resolution and public payloads remain endpoint-specific.
    """
    resp.media = {
        "workspaceId": identity[0],
        "sessionId": identity[1],
        field: value,
    }


class AgentDetailsResource:
    """Expose only cached agent type and configuration identity/name."""

    def __init__(self, store: Store, reader: SessionAgentDetails) -> None:
        """Retain readers only; for example, never update session metadata."""
        self.store = store
        self.reader = reader

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Return inspector metadata for an existing workspace session.

        For example, an unreadable configuration leaves its name unavailable.

        """
        session_id = requested_session_id(req, session_id)
        projection = await _existing_session(self.store, session_id)
        basis = int(str(projection.get("lastActivityEventId") or 0))
        agent = await self.reader.read(session_id, basis)
        _set_scoped_detail(
            resp,
            (self.store.workspace_id, session_id),
            "agent",
            msgspec.to_builtins(agent),
        )


async def _seed_shared_defaults(store: Store, reader: PullRequestTitles) -> None:
    """Seed the reader's read-through memo from the shared cache."""
    read_defaults = getattr(store, "repository_defaults", None)
    if read_defaults is None:
        return
    try:
        reader.seed_defaults(await read_defaults())
    except OperationalError:
        LOGGER.warning("PR target defaults unavailable category=storage")


async def _publish_shared_defaults(store: Store, reader: PullRequestTitles) -> None:
    """Publish this reader's discoveries as a bounded read-through refresh."""
    remember_defaults = getattr(store, "remember_repository_defaults", None)
    if remember_defaults is None:
        return
    try:
        await remember_defaults(reader.default_branches.facts())
    except OperationalError:
        LOGGER.warning("PR target defaults not saved category=storage")


class PullRequestDetailsResource:
    """Fill missing PR titles for the selected existing session only."""

    def __init__(self, store: Store, reader: PullRequestTitles) -> None:
        """Retain readers; for example, merged PRs can resolve a missing name."""
        self.store = store
        self.reader = reader
        self._pending_publish: asyncio.Task[None] | None = None

    def _schedule_default_publish(self) -> None:
        """Publish discoveries in a bounded write-behind task.

        The query handler never awaits the durable write. One pending task
        coalesces concurrent requests; the latest cache facts are read when the
        task runs.
        """
        if self._pending_publish is not None and not self._pending_publish.done():
            return
        self._pending_publish = asyncio.create_task(
            _publish_shared_defaults(self.store, self.reader)
        )

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Read missing titles without changing stored workflow classification.

        For example, a merged PR keeps its stage while gaining a display name.

        """
        session_id = requested_session_id(req, session_id)
        projection = await _existing_session(self.store, session_id)
        prs = msgspec.convert(
            projection.get("pullRequests", []), type=list[PullRequest]
        )
        urls = [pr.url for pr in prs]
        await _seed_shared_defaults(self.store, self.reader)
        titles = await self.reader.read(urls)
        self._schedule_default_publish()
        stack = await self.reader.stack_for(urls)
        _set_scoped_detail(
            resp, (self.store.workspace_id, session_id), "titles", titles
        )
        resp.media["stack"] = stack
        resp.media["lastEventId"] = projection["lastEventId"]
