"""GitHub response frames and a scripted exporter for roadmap reader tests."""

import json
import typing as typ
from unittest import mock

from ishiban.github_app_http import GitHubRateLimitSnapshot
from ishiban.github_app_transport import GitHubGraphQLResponse
from ishiban.roadmap_resolution import ExporterIdentity, ExportOutcome, RoadmapRevision
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.studio_config import StudioServiceConfig, compose_roadmaps
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_exporter import RoadmapExporter
    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.studio_roadmap import RoadmapRead, RoadmapRefresher

FIRST_COMMIT = "1" * 40
SECOND_COMMIT = "2" * 40


def _frame(repository_object: object, name: str) -> GitHubGraphQLResponse:
    """Wrap one repository object in a complete response for ``name``.

    Returns
    -------
    GitHubGraphQLResponse
        A response with no errors and an empty quota snapshot.
    """
    repository = {"nameWithOwner": name, "object": repository_object}
    body = json.dumps({"data": {"repository": repository}}).encode()
    return GitHubGraphQLResponse(body, GitHubRateLimitSnapshot())


def head_frame(
    commit: str | None = FIRST_COMMIT, *, name: str = "a/b"
) -> GitHubGraphQLResponse:
    """Return the default-branch commit, or none for an empty repository.

    Returns
    -------
    GitHubGraphQLResponse
        The cheap commit check that precedes any text download.
    """
    return _frame(None if commit is None else {"oid": commit}, name)


def release_frame(tag: str, commit: str, *, name: str = "a/b") -> GitHubGraphQLResponse:
    """Return the latest published release, for example ``v1.0``, at a commit.

    Returns
    -------
    GitHubGraphQLResponse
        The commit check for the ``release`` revision.
    """
    return _frame({"tagName": tag, "tagCommit": {"oid": commit}}, name)


def roadmap_frame(markdown: str | None, *, name: str = "a/b") -> GitHubGraphQLResponse:
    """Return a complete roadmap or absent object for a GitHub path.

    Returns
    -------
    GitHubGraphQLResponse
        One repository object with a present or absent text blob.
    """
    if markdown is None:
        return _frame(None, name)
    blob = {
        "oid": "abc",
        "text": markdown,
        "byteSize": len(markdown.encode()),
        "isTruncated": False,
    }
    return _frame(blob, name)


async def link_repository(cache: RemoteCacheStore, *names: str) -> None:
    """Link a/b or the named repositories, because only those keep exports."""
    await replace_workspace_repositories(
        cache,
        "w",
        [
            CachedWorkspaceRepoLink(name, index, is_private=True)
            for index, name in enumerate(names or ("a/b",), start=1)
        ],
        "2026-12-11T21:00:00Z",
    )


async def grant_access(cache: RemoteCacheStore) -> None:
    """Record one installation that can read every linked repository."""
    async with cache.engine.begin() as conn:
        await conn.exec_driver_sql(
            "INSERT INTO github_app_installations (installation_id, app_id, "
            "account_login, account_type, repository_selection, fetched_at) "
            "VALUES (1, 1, 'a', 'User', 'all', '2026-12-11T21:00:00Z')"
        )
        await conn.exec_driver_sql(
            "UPDATE github_repositories "
            "SET access_status = 'accessible', installation_id = 1"
        )


def directory_frame(*names: str, repository: str = "a/b") -> GitHubGraphQLResponse:
    """Return a verified directory with decoy links and directories.

    Returns
    -------
    GitHubGraphQLResponse
        Direct file metadata from one docs tree.
    """
    entries = [
        {"type": "tree", "mode": 0o040000, "name": "folder.md"},
        {"type": "blob", "mode": 0o120000, "name": "link.md"},
        *({"type": "blob", "mode": 0o100644, "name": name} for name in names),
    ]
    return _frame({"entries": entries}, repository)


def scripted_github(*frames: GitHubGraphQLResponse) -> mock.AsyncMock:
    """Return a transport mock that answers GraphQL calls in order.

    Returns
    -------
    mock.AsyncMock
        A transport whose ``execute_graphql`` records each request.
    """
    return mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=list(frames)))


def roadmap_refresher(
    store: RemoteCacheStore,
    exporter: RoadmapExporter | None = None,
    *,
    workspace: str = "w",
    clock: cabc.Callable[[], str] | None = None,
) -> RoadmapRefresher:
    """Compose a reader over ``store``, with a scripted exporter by default.

    Returns
    -------
    RoadmapRefresher
        The production wiring, for example for workspace ``"w"``.
    """
    config = StudioServiceConfig(
        workspace,
        workspace,
        store.cache_directory,
        exporter=exporter or ScriptedExporter(),
    )
    return compose_roadmaps(config, store, clock=clock)


async def read_roadmap(
    reader: RoadmapRefresher, github: mock.AsyncMock, *, refresh: bool = False
) -> RoadmapRead:
    """Read a/b through a scripted GitHub transport.

    Returns
    -------
    RoadmapRead
        What the reader established about the repository.
    """
    transport = typ.cast("GitHubAppTransport", github)
    return await reader.refresh(
        transport, "a/b", is_forced=refresh, revision=RoadmapRevision.HEAD
    )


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


class ScriptedExporter:
    """A ``RoadmapExporter`` whose binary digest and results the test controls."""

    def __init__(self, digest: str | None = "a" * 64) -> None:
        """Start with one binary digest and transient failures disabled."""
        self.digest = digest
        self.is_transient = False
        self.exported: list[str] = []

    async def identity(self) -> ExporterIdentity | None:
        """Return the configured digest for a fixed binary path.

        Returns
        -------
        ExporterIdentity or None
            Digest and path, or None after the binary is removed.
        """
        if self.digest is None:
            return None
        return ExporterIdentity(self.digest, "/usr/bin/mapsplice")

    async def export(
        self, markdown: str, identity: ExporterIdentity, *, directory: pathlib.Path
    ) -> ExportOutcome:
        """Record the export and return a version 2 document naming the binary.

        Returns
        -------
        ExportOutcome
            A final export, or a transient failure when configured.
        """
        del directory
        self.exported.append(markdown)
        if self.is_transient:
            return ExportOutcome(None, is_final=False)
        document = {"format_version": 2, "phases": [], "built_by": identity.sha256}
        return ExportOutcome(document, is_final=True)


def scripted_document(
    markdown: str = "# Docs", commit: str = FIRST_COMMIT
) -> mock.AsyncMock:
    """Script one commit check, one roadmap download and one listing.

    Returns
    -------
    mock.AsyncMock
        A transport that can serve exactly one refresh.
    """
    return scripted_github(
        head_frame(commit),
        roadmap_frame(markdown),
        directory_frame(),
    )
