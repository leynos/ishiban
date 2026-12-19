"""Offline Studio provider fixtures shared by sync, route and BDD tests."""

import json
import typing as typ

import httpx2
from test_github_pr_support import (
    TEST_RSA_KEY,
    make_github_app_mock_transport,
    make_installation_payload,
)

from ishiban.github_app_config import GitHubAppConfig
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.storage.remote_cache_queries import CachedIssueWrite
from ishiban.studio_lody import StudioLodyReader
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox

_WS = "ws-1"
_NOW = "2026-12-11T21:20:00Z"


def cached_issue(repository: str) -> CachedIssueWrite:
    """Supply a second issue for filter and access tests, e.g. for leynos/ishiban.

    Returns
    -------
    CachedIssueWrite
        Open issue ready for the cache.
    """
    return CachedIssueWrite(
        repository=repository,
        issue_number=108,
        node_id="I_108",
        title="Add prompts",
        state="open",
        url=f"https://github.com/{repository}/issues/108",
        body_markdown="Only this body mentions a heron.",
        comment_count=0,
        created_at=_NOW,
        updated_at=_NOW,
        fetched_at=_NOW,
        labels=("studio",),
    )


def studio_issue() -> dict[str, object]:
    """Return the stable issue and CodeRabbit comment fixture for Studio.

    Returns
    -------
    dict[str, object]
        One GraphQL issue node with a combined prompt comment.
    """
    return {
        "id": "I_104",
        "number": 104,
        "title": "Add Studio (4.2.1)",
        "state": "OPEN",
        "url": "https://github.com/leynos/ishiban/issues/104",
        "body": "Body text",
        "createdAt": _NOW,
        "updatedAt": _NOW,
        "author": {"login": "leynos"},
        "milestone": None,
        "labels": {"nodes": [{"name": "roadmap"}]},
        "comments": {
            "totalCount": 1,
            "nodes": [
                {
                    "id": "C_9",
                    "author": {"login": "coderabbitai"},
                    "createdAt": _NOW,
                    "updatedAt": _NOW,
                    "body": (
                        "<details><summary>All AI agent prompts combined</summary>\n"
                        "```markdown\nShip Studio step 1.\n```\n</details>"
                    ),
                }
            ],
        },
    }


def _graphql_response(
    request: httpx2.Request, issue_obj: dict[str, object]
) -> httpx2.Response:
    """Return the list or detail fixture selected by one GraphQL query.

    Returns
    -------
    httpx2.Response
        The matching bounded GraphQL fixture response.
    """
    payload = json.loads(request.content.decode("utf-8"))
    query = str(payload.get("query", ""))
    if "query StudioDirectory" in query:
        entries = [
            {"name": name, "type": "blob", "mode": 0o100644}
            for name in (
                "design.md",
                "contents.md",
                "roadmap.md",
                "api.json",
                "api.html",
            )
        ]
        tree = {"nameWithOwner": "leynos/ishiban", "object": {"entries": entries}}
        return httpx2.Response(200, json={"data": {"repository": tree}})
    if "query RoadmapHead" in query:
        repo = {"nameWithOwner": "leynos/ishiban", "object": {"oid": "c" * 40}}
        return httpx2.Response(200, json={"data": {"repository": repo}})
    if "query Roadmap" in query:
        text = "- [ ] 1.2.3 Ship"
        blob = {
            "oid": "abc",
            "text": text,
            "byteSize": len(text),
            "isTruncated": False,
        }
        repo = {"nameWithOwner": "leynos/ishiban", "object": blob}
        return httpx2.Response(200, json={"data": {"repository": repo}})
    if "issue(number:" in query:
        return httpx2.Response(
            200,
            headers={"x-ratelimit-remaining": "4567"},
            json={"data": {"repository": {"issue": issue_obj}}},
        )
    return httpx2.Response(
        200, json={"data": {"repository": {"issues": {"nodes": [issue_obj]}}}}
    )


# Tests search logs and cache files for this marker, so every client must issue it.
LEAK_MARKER = "ghs_bdd_secret_"


def app_transport(
    installations: list[dict[str, object]],
    api_handler: cabc.Callable[[httpx2.Request], httpx2.Response],
) -> GitHubAppTransport:
    """Create a GitHub App client whose responses a test scripts.

    Returns
    -------
    GitHubAppTransport
        In-process client that the test must close.
    """
    return GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            installations,
            token_factory=lambda install_id: f"{LEAK_MARKER}{install_id}",
            api_handler=api_handler,
        ),
    )


def studio_transport(
    *,
    rate_limited: bool = False,
    calls: list[str] | None = None,
    installed: bool = True,
) -> GitHubAppTransport:
    """Create a mocked GitHub App transport for Studio BDD scenarios.

    Returns
    -------
    GitHubAppTransport
        In-process mocked HTTPS GitHub App client.
    """
    installs = [make_installation_payload(101, "leynos")] if installed else []

    def _api(request: httpx2.Request) -> httpx2.Response:
        """Serve issue/comment GraphQL or 429 rate-limit responses.

        Returns
        -------
        httpx2.Response
            Scripted API response.
        """
        if calls is not None:
            calls.append(request.url.path)
        if rate_limited and request.url.path in {
            "/graphql",
            "/repos/leynos/ishiban/issues",
        }:
            return httpx2.Response(429, headers={"Retry-After": "60"})
        if request.url.path == "/repos/leynos/ishiban/issues":
            if request.headers.get("if-none-match") == 'W/"bdd"':
                return httpx2.Response(304, headers={"ETag": 'W/"bdd"'})
            return httpx2.Response(200, headers={"ETag": 'W/"bdd"'}, json=[])
        if request.url.path == "/graphql":
            return _graphql_response(request, studio_issue())
        return httpx2.Response(404)

    return app_transport(installs, _api)


def altered_issue_transport(changes: dict[str, object]) -> GitHubAppTransport:
    """Serve one altered issue, whatever number a query asks for.

    Its list ETag differs from ``studio_transport``, so a filled cache reads
    the list again. For example, ``{"number": 105}`` answers a request for
    issue 104 with another issue.

    Returns
    -------
    GitHubAppTransport
        In-process client that the test must close.
    """

    def _api(request: httpx2.Request) -> httpx2.Response:
        """Answer the list probe, then either GraphQL query.

        Returns
        -------
        httpx2.Response
            Scripted API response.
        """
        if request.url.path == "/graphql":
            return _graphql_response(request, studio_issue() | changes)
        return httpx2.Response(200, headers={"ETag": 'W/"altered"'}, json=[])

    return app_transport([make_installation_payload(101, "leynos")], _api)


class _LinkedReader(StudioLodyReader):
    """Answer the repository list from memory instead of running Lody."""

    def __init__(self, links: tuple[CachedWorkspaceRepoLink, ...]) -> None:
        """Hold the links that every workspace reports."""
        super().__init__()
        self._links = links

    async def list_repositories(
        self, workspace_id: str, workspace_selector: str
    ) -> tuple[CachedWorkspaceRepoLink, ...]:
        """Return the scripted links for any workspace.

        Returns
        -------
        tuple[CachedWorkspaceRepoLink, ...]
            Links given at construction.
        """
        _ = workspace_id, workspace_selector
        return self._links


def linked_reader(*repositories: str, is_private: bool = False) -> StudioLodyReader:
    """Link repositories such as ``leynos/ishiban`` without running Lody.

    Returns
    -------
    StudioLodyReader
        Reader whose repository list never leaves the process.
    """
    return _LinkedReader(
        tuple(
            CachedWorkspaceRepoLink(name, number, is_private=is_private)
            for number, name in enumerate(repositories, start=1)
        )
    )


def studio_service(
    cache_directory: pathlib.Path, reader: StudioLodyReader
) -> StudioService:
    """Create the service that the Studio routes share, with a scripted GitHub.

    Returns
    -------
    StudioService
        Service that the application closes at shutdown.
    """
    return StudioService(
        StudioServiceConfig(
            workspace_id=_WS,
            workspace_slug="leynos",
            cache_directory=cache_directory,
            transport_factory=studio_transport,
            lody_reader=reader,
        )
    )


def stub_lody_catalogues(cmd_mox: CmdMox) -> None:
    """Stub all six Lody list subcommands cleanly for Studio API tests."""
    payloads: dict[str, str] = {
        "github": json.dumps({
            "ok": True,
            "workspaceId": _WS,
            "repositories": [
                {
                    "id": 1,
                    "name": "ishiban",
                    "fullName": "leynos/ishiban",
                    "private": False,
                }
            ],
        }),
        "machine": json.dumps({
            "ok": True,
            "workspaceId": _WS,
            "items": [
                {
                    "id": "m1",
                    "name": "workstation-01",
                    "onlineStatus": "online",
                    "canUse": True,
                    "availability": {},
                    "protocolCapabilities": {},
                    "quota": [],
                }
            ],
        }),
        "agent-config": json.dumps({"ok": True, "workspaceId": _WS, "items": []}),
        "agent-role": json.dumps({"ok": True, "workspaceId": _WS, "items": []}),
        "project": json.dumps({
            "ok": True,
            "workspaceId": _WS,
            "items": [
                {
                    "id": "p1",
                    "name": "ishiban",
                    "kind": "local",
                    "repoFullName": "leynos/ishiban",
                    "machineId": "m1",
                    "localPath": "/srv/ishiban",
                }
            ],
        }),
        "mcp": json.dumps({"ok": True, "workspaceId": _WS, "items": []}),
    }

    def _run(invocation: object) -> tuple[str, str, int]:
        """Return scripted JSON stdout for the invoked Lody subcommand.

        Returns
        -------
        tuple[str, str, int]
            Stdout, stderr, and exit code.
        """
        args = typ.cast("list[str]", getattr(invocation, "args", []))
        return (payloads[args[0]], "", 0)

    cmd_mox.stub("lody").runs(_run)
