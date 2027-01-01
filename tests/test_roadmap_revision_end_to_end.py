"""Carry a roadmap revision from the browser to GitHub and back.

Only the edges are scripted: GitHub's HTTP answers, the linked repository list
and the exporter. The browser part drives the real revision picker against the
real route on a loopback port, so no test writes a response frame by hand.
"""

import asyncio
import contextlib
import json
import socket
import typing as typ
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import uvicorn
from bun_test_capture import capture_bun_test_output
from falcon import asgi, testing
from studio_support import app_transport, linked_reader
from test_github_pr_support import make_installation_payload

from ishiban.roadmap_resolution import ExportOutcome
from ishiban.studio_api import mount_studio
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_service import StudioService
from tests import studio_roadmap_support as support

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.roadmap_resolution import ExporterIdentity

_UPSTREAM = "team/ortho-config"
_ROUTE = "/api/v1/studio/roadmap"
_HEAD, _MAIN, _RELEASE = "a" * 40, "b" * 40, "c" * 40
# The selector in each commit query, and the object that GitHub returns for it.
_REFS: dict[str, dict[str, object]] = {
    'expression:"HEAD"': {"oid": _HEAD},
    'expression:"refs/heads/main"': {"oid": _MAIN},
    "object:latestRelease": {"tagName": "v1.0", "tagCommit": {"oid": _RELEASE}},
}
# The release has finished the task that main still has open.
_TEXTS = {_HEAD: "open", _MAIN: "open", _RELEASE: "done"}


class _StateExporter(support.ScriptedExporter):
    """Export one upstream task whose state is the whole roadmap text."""

    async def export(
        self, markdown: str, identity: ExporterIdentity, *, directory: pathlib.Path
    ) -> ExportOutcome:
        """Return a version 4 export, for example with 2.1.9 done.

        Returns
        -------
        ExportOutcome
            A final export with one phase, step and task.
        """
        del directory, identity
        empty = {"requires": [], "entries": []}
        task = {
            **empty,
            "number": "2.1.9",
            "title": "Upstream work",
            "state": markdown,
            "details": [],
            "external_requires": [],
        }
        step = {**empty, "number": "2.1", "title": "Step", "question": None}
        phase = {**empty, "number": "2", "title": "Phase", "trailing": []}
        steps = [{**step, "trailing": [], "tasks": [task]}]
        document = {"format_version": 4, "phases": [{**phase, "steps": steps}]}
        return ExportOutcome(document, is_final=True)


class _GitHub:
    """Answer the roadmap queries for one repository and record each selector."""

    def __init__(self) -> None:
        """Start with no recorded commit checks."""
        self.selectors: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Resolve a ref, or return the roadmap pinned to a resolved commit.

        Returns
        -------
        httpx2.Response
            One complete GraphQL answer for the upstream repository.
        """
        payload = json.loads(request.content)
        if expression := payload["variables"].get("expression"):
            text = _TEXTS[expression.partition(":")[0]]
            found: dict[str, object] = {
                "oid": "abc",
                "text": text,
                "byteSize": len(text),
                "isTruncated": False,
            }
        else:
            selector = next(key for key in _REFS if key in payload["query"])
            self.selectors.append(selector)
            found = _REFS[selector]
        repository = {"nameWithOwner": _UPSTREAM, "object": found}
        return httpx2.Response(200, json={"data": {"repository": repository}})


@contextlib.asynccontextmanager
async def _studio_app(
    tmp_path: pathlib.Path, github: _GitHub
) -> cabc.AsyncIterator[asgi.App]:
    """Mount the Studio routes over a workspace that links one upstream.

    Yields
    ------
    asgi.App
        The application, whose service closes on exit.
    """
    installations = [make_installation_payload(101, "team")]
    service = StudioService(
        StudioServiceConfig(
            workspace_id="ws-1",
            workspace_slug="leynos",
            cache_directory=tmp_path / "cache",
            transport_factory=lambda: app_transport(installations, github),
            lody_reader=linked_reader("team/weaver", _UPSTREAM),
            exporter=_StateExporter(),
        )
    )
    app = asgi.App()
    mount_studio(app, service)
    await service.initialize()
    try:
        yield app
    finally:
        await service.close()


@contextlib.asynccontextmanager
async def _served(app: asgi.App) -> cabc.AsyncIterator[str]:
    """Serve the application on a free loopback port.

    Yields
    ------
    str
        The origin, for example ``http://127.0.0.1:43125``.
    """
    with socket.create_server(("127.0.0.1", 0)) as listener:
        config = uvicorn.Config(app, lifespan="off", log_config=None)
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            # A bound listener queues requests until the server accepts them.
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await serving


@pytest.mark.asyncio
async def test_route_carries_each_revision_to_github(tmp_path: pathlib.Path) -> None:
    """Each revision selects its own ref, and its copy answers for no other.

    A release is checked on every read, because its tag can move.
    """
    expected = {
        "": ("head", "head", _HEAD),
        "&revision=main": ("main", "main", _MAIN),
        "&revision=release": ("release", "v1.0", _RELEASE),
    }
    github = _GitHub()
    async with (
        _studio_app(tmp_path, github) as app,
        testing.ASGIConductor(app) as client,
    ):
        for is_repeated in (False, True):
            for query, answer in expected.items():
                response = await client.get(f"{_ROUTE}?repo={_UPSTREAM}{query}")
                assert response.status_code == 200, "Read the linked repository."
                document = response.json
                repeated = "revalidated" if answer[0] == "release" else "cached"
                assert document["freshness"] == (
                    repeated if is_repeated else "refreshed"
                ), "Reuse a copy unless its ref can move."
                assert document["workspaceId"] == "ws-1", "Name the workspace."
                assert document["repository"] == _UPSTREAM, "Name the repository."
                resolved = tuple(
                    document[field] for field in ("revision", "refName", "commitOid")
                )
                assert resolved == answer, "Answer with the requested revision."
                assert document["markdown"] == _TEXTS[answer[-1]], "Pin the text."
    assert github.selectors == [*_REFS, "object:latestRelease"], (
        "Ask GitHub for each ref once, then for the release again."
    )


@pytest.mark.asyncio
async def test_browser_applies_the_revision_that_the_server_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The picker's request changes completion in both views from real responses."""
    github = _GitHub()
    async with _studio_app(tmp_path, github) as app, _served(app) as origin:
        monkeypatch.setenv("ISHIBAN_REVISION_SERVER", origin)
        captured = json.loads(
            await capture_bun_test_output(
                tmp_path,
                test_file="tests/roadmap-revision-contract.test.tsx",
                variable="ISHIBAN_REVISION_CAPTURE",
            )
        )
    assert {urlsplit(url).path for url in captured} == {_ROUTE}, "Read roadmaps only."
    queries = [parse_qs(urlsplit(url).query) for url in captured]
    assert [(query["repo"], query["revision"]) for query in queries] == [
        ([_UPSTREAM], ["main"]),
        (["team/tools"], ["main"]),
        ([_UPSTREAM], ["release"]),
    ], "Read each direct upstream, then only the changed selection."
    assert github.selectors == list(_REFS)[1:], (
        "Resolve main, then the release, and never ask about an unlinked repository."
    )
