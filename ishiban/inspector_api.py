"""Read inspector metadata and refresh title memos without exposing secrets.

Agent and pull-request routes accept legacy requests without a selection.
Otherwise, require paired ``workspaceId`` and ``lastEventId`` fields and parse
the revision with ``ishiban.detail_pagination.parse_event_id``. Malformed
selections return 400. Workspace or revision conflicts return 409 before
agent lookups or title memo operations. Only POST refreshes cached titles.
Agent details expose display names without revealing configuration secrets.
"""

import typing as typ

import falcon
import msgspec
from sqlalchemy.exc import OperationalError

from ishiban import diagnostics
from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.detail_pagination import parse_event_id
from ishiban.domain import PullRequest, StorageUnavailableError
from ishiban.session_identity import is_safe_session_id
from ishiban.session_read_diagnostics import agent_projection_failure

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.pull_request_details import PullRequestTitles
    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store

LOGGER = diagnostics.get_logger(__name__)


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


def _selection_field(value: object) -> str:
    """Require a single nonempty query value for each selection field.

    Returns
    -------
    str
        The original text, including any opaque workspace punctuation.

    Raises
    ------
    falcon.HTTPBadRequest
        For example, repeated values arrive as a list and are rejected.
    """
    if not isinstance(value, str):
        raise falcon.HTTPBadRequest(
            description="Supply one workspaceId and lastEventId."
        )
    if not value or "\0" in value:
        raise falcon.HTTPBadRequest(description="Invalid selection field.")
    return value


def _expected_revision(req: asgi.Request, workspace_id: str) -> int | None:
    """Validate the optional workspace and journal revision as one selection.

    Returns
    -------
    int or None
        For example, a legacy request with neither field has no precondition.

    Raises
    ------
    falcon.HTTPBadRequest
        If the pair is incomplete, repeated or malformed.
    falcon.HTTPConflict
        If the selection belongs to another workspace.
    """
    workspace = req.params.get("workspaceId")
    revision = req.params.get("lastEventId")
    if workspace is None and revision is None:
        return None
    workspace = _selection_field(workspace)
    try:
        expected = parse_event_id(_selection_field(revision))
    except ValueError as error:
        raise falcon.HTTPBadRequest(description="Invalid lastEventId.") from error
    if workspace != workspace_id:
        raise falcon.HTTPConflict(description="Inspector workspace changed.")
    return expected


async def _existing_session(
    req: asgi.Request, store: Store, session_id: str
) -> dict[str, object]:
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
    falcon.HTTPConflict
        If the selected session has a different journal revision.
    """
    expected = _expected_revision(req, store.workspace_id)
    projection = await store.session_projection(session_id)
    if projection is None:
        raise falcon.HTTPNotFound
    if expected is not None and expected != projection["lastEventId"]:
        raise falcon.HTTPConflict(description="Inspector session changed.")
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

    def __init__(self, reader: SessionReads) -> None:
        """Retain readers only; for example, never update session metadata."""
        self.reader = reader

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Return inspector metadata for an existing workspace session.

        For example, an unreadable configuration leaves its name unavailable.

        Raises
        ------
        falcon.HTTPNotFound
            If the requested session is absent.
        falcon.HTTPServiceUnavailable
            If storage cannot confirm the requested session's initial revision.
        falcon.HTTPConflict
            If the requested revision has changed.
        """
        session_id = requested_session_id(req, session_id)
        expected = _expected_revision(req, self.reader.queries.workspace_id)
        try:
            projection = await self.reader.queries.projection(session_id)
        except StorageUnavailableError as error:
            agent_projection_failure(
                self.reader.queries.workspace_id, session_id, error
            )
            raise falcon.HTTPServiceUnavailable(
                description="Session metadata storage is unavailable."
            ) from error
        if projection is None:
            raise falcon.HTTPNotFound
        if expected is not None and expected != projection.event_revision:
            raise falcon.HTTPConflict(description="Inspector session changed.")
        agent = await self.reader.lookup(
            session_id, projection, lambda ports: ports.agent, show=True
        )
        _set_scoped_detail(
            resp,
            (self.reader.queries.workspace_id, session_id),
            "agent",
            msgspec.to_builtins(agent.value),
        )
        resp.media["lastEventId"] = projection.event_revision
        resp.media["outcome"] = agent.status.value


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
    req: asgi.Request, store: Store, session_id: str
) -> tuple[dict[str, object], list[str]]:
    """Load the selected session's projection and associated PR URLs.

    Returns
    -------
    tuple of dict and list
        The current projection and its associated PR URLs.
    """
    projection = await _existing_session(req, store, session_id)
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
        projection, urls = await _session_pr_urls(req, self.store, session_id)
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

        The revision check precedes the refresh. It does not lock the session
        projection while the upstream request runs.
        """
        session_id = requested_session_id(req, session_id)
        projection, urls = await _session_pr_urls(req, self.store, session_id)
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
