"""Verify selection checks on agent reads, title reads and title refreshes.

The in-memory projection store and recording reader share the pull-request
URL fixture from ``test_inspector_default_cache``. Malformed or duplicate fields
must return 400 and workspace or revision conflicts must return 409 without
starting an agent lookup or title memo work. After a revision change, each
title request must recheck the selection even if a previous refresh succeeded.
"""

import typing as typ
from unittest import mock

import pytest
from falcon import asgi, testing
from hypothesis import example, given, settings
from hypothesis import strategies as st
from test_inspector_default_cache import A_URL

from ishiban.default_branch_cache import SharedDefaultBranchFact
from ishiban.inspector_api import AgentDetailsResource, PullRequestDetailsResource
from ishiban.pull_request_details import PullRequestTitles, TitleRefresh
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.session_reads import SessionReads

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage import Store


class _ProjectionStore:
    """Return one projection and one shared default without a database."""

    workspace_id = "workspace"

    def __init__(self) -> None:
        """Start without any shared-default reads recorded."""
        self.repository_default_calls = 0
        self.revision = 7
        self.revisions: dict[str, int] = {}

    async def session_projection(self, session_id: str) -> dict[str, object]:
        """Return the inspector projection for any requested session.

        Returns
        -------
        dict of str to object
            One associated PR and its journal cursor.
        """
        return {
            "pullRequests": [{"url": A_URL, "status": "open"}],
            "lastEventId": self.revisions.get(session_id, self.revision),
        }

    async def repository_defaults(self) -> dict[str, SharedDefaultBranchFact]:
        """Return one shared repository default.

        Returns
        -------
        dict of str to SharedDefaultBranchFact
            Branch facts by repository.
        """
        self.repository_default_calls += 1
        return {"example/a": SharedDefaultBranchFact("main", 100.0, 100.0)}


class _RecordingReader:
    """Record named reader operations for the GET-path contract."""

    def __init__(self) -> None:
        """Start with no recorded reader operations."""
        self.calls: list[tuple[str, object]] = []

    def seed_defaults(self, values: cabc.Mapping[str, SharedDefaultBranchFact]) -> None:
        """Record one shared-default seed operation."""
        self.calls.append(("seed_defaults", dict(values)))

    def record_uses(self, urls: list[str]) -> None:
        """Record one cache-use operation."""
        self.calls.append(("record_uses", list(urls)))

    async def refresh(self, urls: list[str]) -> TitleRefresh:
        """Record one command-step refresh.

        Returns
        -------
        TitleRefresh
            A complete refresh result with no titles.
        """
        self.calls.append(("refresh", list(urls)))
        return TitleRefresh({}, is_partial=False)

    async def read(self, urls: list[str]) -> dict[str, str]:
        """Record one title read and return no titles.

        Returns
        -------
        dict of str to str
            An empty title map.
        """
        self.calls.append(("read", list(urls)))
        return {}

    async def stack_for(self, urls: list[str]) -> dict[str, object]:
        """Record one stack projection and return one empty map per URL.

        Returns
        -------
        dict of str to object
            Empty stack facts keyed by URL.
        """
        self.calls.append(("stack_for", list(urls)))
        return {url: {} for url in urls}


@pytest.mark.asyncio
async def test_inspector_post_seeds_records_uses_and_refreshes() -> None:
    """The explicit command seeds, records uses and refreshes the memo."""
    reader = _RecordingReader()
    resource = PullRequestDetailsResource(
        typ.cast("Store", _ProjectionStore()),
        typ.cast("PullRequestTitles", reader),
    )
    resp = asgi.Response()

    await resource.on_post(testing.create_asgi_req(), resp, "session-1")

    assert [name for name, _ in reader.calls] == [
        "seed_defaults",
        "record_uses",
        "refresh",
    ], "The command must seed, record uses and refresh in order."
    assert reader.calls[1][1] == [A_URL], (
        "The recorded uses must cover the requested PR URLs."
    )
    assert resp.media["refresh"] == {
        "isPartial": False,
        "failure": None,
        "defaults": "ok",
    }, "The command must return its typed partial and failure state."
    assert resp.media["lastEventId"] == 7, (
        "The response must preserve the projection's journal cursor."
    )


@pytest.mark.asyncio
async def test_inspector_get_reads_cached_facts_without_upstream_or_memo_writes() -> (
    None
):
    """The GET query reads the projection and cached facts only."""
    reader = _RecordingReader()
    store = _ProjectionStore()
    resource = PullRequestDetailsResource(
        typ.cast("Store", store),
        typ.cast("PullRequestTitles", reader),
    )
    resp = asgi.Response()

    await resource.on_get(testing.create_asgi_req(), resp, "session-1")

    assert [name for name, _ in reader.calls] == ["read", "stack_for"], (
        "The GET path must not seed, record uses or refresh the memo."
    )
    assert store.repository_default_calls == 0, (
        "The GET query must not read the shared default-branch store."
    )
    assert resp.media["titles"] == {}, "The query returns the cached titles."
    assert resp.media["lastEventId"] == 7, (
        "The response must preserve the projection's journal cursor."
    )


class _Inspector:
    """Exercise the three scoped routes against one changing projection."""

    def __init__(self) -> None:
        """Share one workspace and revision map across the request boundaries."""
        self.store = _ProjectionStore()
        self.titles = _RecordingReader()
        self.agent = mock.create_autospec(SessionReads, instance=True)
        self.agent.queries = mock.Mock(
            workspace_id=self.store.workspace_id,
            projection=mock.AsyncMock(side_effect=self._projection),
        )
        self.app = asgi.App()
        self.app.add_route("/agent", AgentDetailsResource(self.agent))
        self.app.add_route(
            "/titles",
            PullRequestDetailsResource(
                typ.cast("Store", self.store),
                typ.cast("PullRequestTitles", self.titles),
            ),
        )

    def _projection(self, session_id: str) -> mock.Mock:
        """Return the same watermark the title reader would see.

        Returns
        -------
        mock.Mock
            The session's event revision, initially seven.
        """
        return mock.Mock(
            event_revision=self.store.revisions.get(session_id, self.store.revision)
        )

    def assert_idle(self) -> None:
        """Reject before starting an agent lookup or any title memo work."""
        self.agent.lookup.assert_not_called()
        assert not self.titles.calls, "Do not seed, use, refresh or read titles."
        assert self.store.repository_default_calls == 0, "Do not load shared defaults."


async def _request_selection(
    api: testing.ASGIConductor, query: str
) -> list[testing.Result]:
    """Send the same browser scope independently to all three routes.

    Returns
    -------
    list of testing.Result
        Agent read, title read and title refresh responses, in order.
    """
    return [
        await api.simulate_get(f"/agent?{query}"),
        await api.simulate_get(f"/titles?{query}"),
        await api.simulate_post(f"/titles?{query}"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("workspaceId=other&lastEventId=7", 409),
        ("workspaceId=workspace&lastEventId=6", 409),
        ("workspaceId=workspace&lastEventId=8", 409),
        ("workspaceId=workspace", 400),
        ("lastEventId=7", 400),
        ("workspaceId=&lastEventId=7", 400),
        ("workspaceId=%00&lastEventId=7", 400),
        ("workspaceId=workspace&lastEventId=", 400),
        ("workspaceId=workspace&lastEventId=7.0", 400),
        ("workspaceId=workspace&lastEventId=-1", 400),
        ("workspaceId=workspace&lastEventId=9223372036854775808", 400),
        ("workspaceId=other&workspaceId=workspace&lastEventId=7", 400),
        ("workspaceId=workspace&lastEventId=6&lastEventId=7", 400),
    ],
)
async def test_invalid_scope_starts_no_inspector_work(
    query: str, expected: int
) -> None:
    """Reject malformed or stale selections before any reader or memo work."""
    inspector = _Inspector()
    async with testing.ASGIConductor(inspector.app) as api:
        responses = await _request_selection(api, f"sessionId=session-1&{query}")
    inspector.assert_idle()
    assert [response.status_code for response in responses] == [expected] * 3, (
        "Every inspector operation enforces the selection independently."
    )


@pytest.mark.asyncio
async def test_later_title_command_rechecks_the_original_selection() -> None:
    """A previous success cannot authorize a refresh of a newer projection."""
    store = _ProjectionStore()
    reader = _RecordingReader()
    app = asgi.App()
    app.add_route(
        "/titles/{session_id}",
        PullRequestDetailsResource(
            typ.cast("Store", store), typ.cast("PullRequestTitles", reader)
        ),
    )
    path = "/titles/session-1?workspaceId=workspace&lastEventId=7"
    async with testing.ASGIConductor(app) as api:
        first = await api.simulate_post(path)
        assert first.status_code == 200, "Admit the selected revision."
        previous = list(reader.calls)
        store.revision += 1
        late = await api.simulate_post(path)
        cached = await api.simulate_get(path)
    assert reader.calls == previous, "Never refresh or read a newer selection."
    assert store.repository_default_calls == 1, "Only seed the first refresh."
    assert late.status_code == cached.status_code == 409, "Require a fresh selection."


def _assert_scope_admitted(
    inspector: _Inspector, responses: list[testing.Result], session: str, current: int
) -> None:
    """Verify the current session and watermark at both lookup and response."""
    inspector.agent.lookup.assert_awaited_once()
    args = inspector.agent.lookup.await_args.args
    assert args[0] == session, "Look up only the requested session."
    assert args[1].event_revision == current, "Use the current projection."
    assert [name for name, _ in inspector.titles.calls] == [
        "read",
        "stack_for",
        "seed_defaults",
        "record_uses",
        "refresh",
    ], "Execute each admitted operation once."
    for response in responses:
        assert response.json["workspaceId"] == "workspace", (
            "Echo the admitted workspace."
        )
        assert response.json["sessionId"] == session, "Keep the selected identity."
        assert response.json["lastEventId"] == current, "Echo only current revisions."


@example(
    steps=[
        ("s1", 0, "workspace"),
        ("s2", 3, "workspace"),
        ("s1", 0, "workspace"),
        ("s1", 2, "workspace"),
        ("s1", 0, "other"),
        ("s2", 0, ""),
        ("s1", 0, "workspace"),
    ]
)
@given(
    steps=st.lists(
        st.tuples(
            st.sampled_from(["s1", "s2", "s3"]),
            st.just(0) | st.integers(min_value=1, max_value=1000),
            st.sampled_from(["workspace", "other", ""]),
        ),
        min_size=2,
        max_size=8,
    )
)
@settings(max_examples=24, deadline=None)
@pytest.mark.asyncio
async def test_inspector_rechecks_each_selection_after_revision_changes(
    steps: list[tuple[str, int, str]],
) -> None:
    """An edit after selection invalidates that request but no sibling's revision."""
    inspector = _Inspector()
    revisions = inspector.store.revisions
    async with testing.ASGIConductor(inspector.app) as api:
        for session, change, workspace in steps:
            selected = revisions.get(session, 7)
            current = revisions[session] = selected + change
            inspector.agent.lookup.reset_mock()
            inspector.agent.lookup.return_value = ReadResult(ReadStatus.EMPTY, current)
            inspector.titles.calls.clear()
            inspector.store.repository_default_calls = 0
            query = (
                f"sessionId={session}&workspaceId={workspace}&lastEventId={selected}"
            )
            responses = await _request_selection(api, query)
            expected = 200 if workspace == "workspace" and selected == current else 409
            if not workspace:
                expected = 400
            assert [response.status_code for response in responses] == [expected] * 3, (
                "Validate every request against this session's current scope."
            )
            if expected == 200:
                _assert_scope_admitted(inspector, responses, session, current)
            else:
                inspector.assert_idle()
