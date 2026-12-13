"""Inspector route command and query boundaries."""

import typing as typ

import pytest
from falcon import asgi
from test_inspector_default_cache import A_URL

from ishiban.default_branch_cache import SharedDefaultBranchFact
from ishiban.inspector_api import PullRequestDetailsResource
from ishiban.pull_request_details import PullRequestTitles, TitleRefresh

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage import Store


class _ProjectionStore:
    """Return one projection and one shared default without a database."""

    workspace_id = "workspace"

    def __init__(self) -> None:
        """Start without any shared-default reads recorded."""
        self.repository_default_calls = 0

    async def session_projection(self, session_id: str) -> dict[str, object]:
        """Return the inspector projection for any requested session.

        Returns
        -------
        dict of str to object
            One associated PR and its journal cursor.
        """
        _ = session_id
        return {
            "pullRequests": [{"url": A_URL, "status": "open"}],
            "lastEventId": 7,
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

    await resource.on_post(typ.cast("asgi.Request", object()), resp, "session-1")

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

    await resource.on_get(typ.cast("asgi.Request", object()), resp, "session-1")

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
