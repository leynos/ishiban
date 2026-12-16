"""Workspace-local roadmap reads for the copy-only Studio page.

A recent shared publication serves a linked repository without a GitHub read.
The export is reused while that commit and the ``mapsplice`` binary digest are
unchanged; otherwise the text at that exact commit is fetched and exported
again. The collector and explicit refreshes revalidate against GitHub.
"""

import asyncio
import functools
import typing as typ

import msgspec

from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_exporter import UNAVAILABLE, MapspliceExporter
from ishiban.roadmap_resolution import ResolutionPorts, RoadmapSource
from ishiban.storage.remote_cache_clock import utc_now_iso
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_github_readers import record_graphql_quota
from ishiban.studio_responses import StudioResponse
from ishiban.studio_roadmap_github import (
    BLOB_QUERY,
    REVISION_QUERIES,
    decode_revision,
    decode_roadmap,
)

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_resolution import Resolution, RoadmapKey, RoadmapRef
    from ishiban.storage.remote_cache import RemoteCacheStore


class Roadmaps:
    """Resolve a repository against the shared, app-bound Studio cache."""

    def __init__(
        self,
        workspace: str,
        store: RemoteCacheStore,
        exporter: MapspliceExporter | None = None,
    ) -> None:
        """Bind the shared document store and exporter for this workspace."""
        self._workspace = workspace
        self._store = store
        self._exporter = exporter or MapspliceExporter()
        self._lock = asyncio.Lock()

    async def read(
        self,
        transport: GitHubAppTransport,
        repository: str,
        *,
        refresh: bool,
        revision: str = "head",
    ) -> StudioResponse:
        """Return a linked roadmap, for example after selecting leynos/mapsplice.

        ``refresh`` skips the shared freshness window, not the commit-keyed cache: an
        unchanged commit and binary still reuse the stored export.

        Returns
        -------
        StudioResponse
            Document or a fixed error status.
        """
        async with self._lock:
            try:
                resolved = await self._resolve(
                    transport, repository, refresh=refresh, revision=revision
                )
            except GitHubAppError, TimeoutError, ValueError, msgspec.DecodeError:
                return StudioResponse({}, status_code=503)
            if resolved.source is None or resolved.ref is None:
                return StudioResponse({}, status_code=404)
            payload = self._payload(repository, resolved.source)
            payload.update(
                revision=revision, refName=resolved.ref.name, commitOid=resolved.ref.oid
            )
            return StudioResponse({**payload, "freshness": resolved.freshness})

    async def collect(self, transport: GitHubAppTransport, repository: str) -> bool:
        """Revalidate a linked repository even when the API has a warm row.

        Returns
        -------
        bool
            False for transient exports so the change remains unacknowledged.
        """
        async with self._lock:
            result = await self._resolve(transport, repository, refresh=True)
            return result.is_final

    async def _resolve(
        self,
        transport: GitHubAppTransport,
        repository: str,
        *,
        refresh: bool,
        revision: str = "head",
    ) -> Resolution:
        """Bind one exporter identity and the shared publication adapters.

        Returns
        -------
        Resolution
            The result of applying the document policy to this repository.
        """
        digest, binary = await self._exporter.identity()
        render = None
        if binary is not None and digest != UNAVAILABLE:
            render = functools.partial(
                self._exporter.export,
                binary=binary,
                directory=self._store.cache_directory / "tmp",
            )
        ports = ResolutionPorts(
            head=functools.partial(self._head, transport, revision),
            text=functools.partial(self._fetch, transport),
            publications=SharedPublications(self._store, utc_now_iso(), revision),
            render=render,
        )
        return await ports.resolve(repository, digest, refresh=refresh)

    async def _head(
        self, transport: GitHubAppTransport, revision: str, repository: str
    ) -> RoadmapRef | None:
        """Resolve a branch or release without downloading roadmap text.

        Returns
        -------
        RoadmapRef or None
            Verified commit and name, or None for an absent revision.
        """
        owner, name = repository.split("/")
        response = await transport.execute_graphql(
            owner, REVISION_QUERIES[revision], variables={"owner": owner, "name": name}
        )
        await record_graphql_quota(self._store, repository, response.rate_limit)
        return decode_revision(response.body, repository, revision)

    async def _fetch(
        self, transport: GitHubAppTransport, key: RoadmapKey, path: str
    ) -> RoadmapSource | None:
        """Read a single path at a verified commit.

        Returns
        -------
        RoadmapSource or None
            The complete text or a confirmed missing path.
        """
        owner, name = key.repository.split("/")
        response = await transport.execute_graphql(
            owner,
            BLOB_QUERY,
            variables={
                "owner": owner,
                "name": name,
                "expression": f"{key.commit_oid}:{path}",
            },
        )
        await record_graphql_quota(self._store, key.repository, response.rate_limit)
        blob = decode_roadmap(response.body, key.repository)
        if blob is None:
            return None
        return RoadmapSource(path, blob.oid, blob.text)

    def _payload(self, repository: str, source: RoadmapSource) -> dict[str, object]:
        """Return the browser document for one source.

        Returns
        -------
        dict
            Repository, workspace, path, blob, Markdown and export.
        """
        return {
            "repository": repository,
            "workspaceId": self._workspace,
            "path": source.path,
            "oid": source.blob_oid,
            "markdown": source.markdown,
            "export": source.export,
        }
