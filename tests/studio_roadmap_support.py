"""GitHub response frames and a scripted exporter for roadmap reader tests."""

import json
import typing as typ
from unittest import mock

from ishiban.github_app_http import GitHubRateLimitSnapshot
from ishiban.github_app_transport import GitHubGraphQLResponse
from ishiban.roadmap_exporter import ExportOutcome, MapspliceExporter

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.studio_responses import StudioResponse
    from ishiban.studio_roadmap import Roadmaps

FIRST_COMMIT = "1" * 40
SECOND_COMMIT = "2" * 40


def _frame(repository_object: object) -> GitHubGraphQLResponse:
    """Wrap one repository object in a complete a/b response.

    Returns
    -------
    GitHubGraphQLResponse
        A response with no errors and an empty quota snapshot.
    """
    repository = {"nameWithOwner": "a/b", "object": repository_object}
    body = json.dumps({"data": {"repository": repository}}).encode()
    return GitHubGraphQLResponse(body, GitHubRateLimitSnapshot())


def head_frame(commit: str | None = FIRST_COMMIT) -> GitHubGraphQLResponse:
    """Return the default-branch commit, or none for an empty repository.

    Returns
    -------
    GitHubGraphQLResponse
        The cheap commit check that precedes any text download.
    """
    return _frame(None if commit is None else {"oid": commit})


def roadmap_frame(markdown: str | None) -> GitHubGraphQLResponse:
    """Return a complete roadmap or absent object for a GitHub path.

    Returns
    -------
    GitHubGraphQLResponse
        One repository object with a present or absent text blob.
    """
    if markdown is None:
        return _frame(None)
    return _frame({
        "oid": "abc",
        "text": markdown,
        "byteSize": len(markdown.encode()),
        "isTruncated": False,
    })


def scripted_github(*frames: GitHubGraphQLResponse) -> mock.AsyncMock:
    """Return a transport mock that answers GraphQL calls in order.

    Returns
    -------
    mock.AsyncMock
        A transport whose ``execute_graphql`` records each request.
    """
    return mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=list(frames)))


async def read_roadmap(
    reader: Roadmaps, github: mock.AsyncMock, *, refresh: bool = False
) -> StudioResponse:
    """Read a/b through a scripted GitHub transport.

    Returns
    -------
    StudioResponse
        The reader's response for the repository.
    """
    transport = typ.cast("GitHubAppTransport", github)
    return await reader.read(transport, "a/b", refresh=refresh)


def requested_expressions(github: mock.AsyncMock) -> list[str]:
    """Return the blob expressions requested so far, in order.

    Returns
    -------
    list of str
        Values such as ``"<commit>:docs/roadmap.md"``.
    """
    calls = github.execute_graphql.call_args_list
    return [
        call.kwargs["variables"]["expression"]
        for call in calls
        if "expression" in call.kwargs["variables"]
    ]


class ScriptedExporter(MapspliceExporter):
    """An exporter whose binary digest and results the test controls."""

    def __init__(self, digest: str = "a" * 64) -> None:
        """Start with one binary digest and transient failures disabled."""
        super().__init__()
        self.digest = digest
        self.is_transient = False
        self.exported: list[str] = []

    async def identity(self) -> tuple[str, str | None]:
        """Return the configured digest for a fixed binary path.

        Returns
        -------
        tuple
            Digest and path.
        """
        return self.digest, "/usr/bin/mapsplice"

    async def export(
        self, markdown: str, binary: str, directory: pathlib.Path
    ) -> ExportOutcome:
        """Record the export and return a version 2 document naming the binary.

        Returns
        -------
        ExportOutcome
            A final export, or a transient failure when configured.
        """
        del binary, directory
        self.exported.append(markdown)
        if self.is_transient:
            return ExportOutcome(None, is_final=False)
        document = {"format_version": 2, "phases": [], "built_by": self.digest}
        return ExportOutcome(document, is_final=True)
