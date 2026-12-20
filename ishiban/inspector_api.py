"""Read inspector metadata lazily without exposing configuration secrets.

For example, the inspector may resolve a configuration display name while the
Lody CLI session identity remains available immediately from its projection.
"""

import logging
import typing as typ

import falcon
import msgspec
from sqlalchemy.exc import OperationalError

from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.domain import PullRequest
from ishiban.legacy_reads import legacy_reader_for
from ishiban.session_identity import is_safe_session_id
from ishiban.storage.collector_boundary import StorageUnavailableError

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
        agent = None
        try:
            reader = await legacy_reader_for(self.store, session_id, self.reader)
        except StorageUnavailableError:
            reader = None
        if reader is not None:
            agent = await reader.read(session_id, basis)
        _set_scoped_detail(
            resp,
            (self.store.workspace_id, session_id),
            "agent",
            msgspec.to_builtins(agent),
        )


async def _seed_shared_defaults(
    store: Store, reader: PullRequestTitles
) -> SharedDefaultsStatus:
    """Seed the reader's read-through memo from the shared cache.

    Returns
    -------
    SharedDefaultsStatus
        ``storage`` when the shared store could not be read, else ``ok``.
    """
    try:
        reader.seed_defaults(await store.repository_defaults())
    except OperationalError:
        LOGGER.warning("PR target defaults unavailable category=storage")
        return SharedDefaultsStatus.STORAGE
    return SharedDefaultsStatus.OK


async def _session_pr_urls(
    store: Store, session_id: str
) -> tuple[dict[str, object], list[str]]:
    """Load the selected session's projection and associated PR URLs.

    Returns
    -------
    tuple of dict and list
        The current projection and its associated PR URLs.
    """
    projection = await _existing_session(store, session_id)
    prs = msgspec.convert(projection.get("pullRequests", []), type=list[PullRequest])
    return projection, [pr.url for pr in prs]


class PullRequestDetailsResource:
    """Fill missing PR titles for the selected existing session only."""

    def __init__(self, store: Store, reader: PullRequestTitles) -> None:
        """Retain readers; for example, merged PRs can resolve a missing name."""
        self.store = store
        self.reader = reader

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Return cached titles and stack facts without upstream memo writes.

        The projection read supplies only the session identity, PR URLs and
        journal cursor; no lookup, seed or use recording runs in this query.

        """
        session_id = requested_session_id(req, session_id)
        projection, urls = await _session_pr_urls(self.store, session_id)
        titles = await self.reader.read(urls)
        stack = await self.reader.stack_for(urls)
        _set_scoped_detail(
            resp, (self.store.workspace_id, session_id), "titles", titles
        )
        resp.media["stack"] = stack
        resp.media["lastEventId"] = projection["lastEventId"]

    async def on_post(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Refresh the selected session's title memo as an explicit command.

        For example, the client calls this before the read-only detail query so
        the GET never performs a GitHub lookup or memo write.
        """
        session_id = requested_session_id(req, session_id)
        projection, urls = await _session_pr_urls(self.store, session_id)
        defaults = await _seed_shared_defaults(self.store, self.reader)
        self.reader.record_uses(urls)
        refresh = await self.reader.refresh(urls)
        _set_scoped_detail(
            resp,
            (self.store.workspace_id, session_id),
            "refresh",
            {
                "isPartial": refresh.is_partial,
                "failure": refresh.failure,
                "defaults": defaults.value,
            },
        )
        resp.media["lastEventId"] = projection["lastEventId"]
