"""Send the roadmap queries to GitHub and record the quota that each one used.

``studio_roadmap_github`` holds the queries and their decoders.
``studio_config.compose_roadmaps`` binds a :class:`GitHubRoadmaps` to one refresh,
for example of a/b.
"""

import dataclasses as dc
import typing as typ

from ishiban.roadmap_resolution import RoadmapSource
from ishiban.storage.remote_cache_repositories import record_graphql_quota
from ishiban.studio_github_directory import DIRECTORY_QUERY
from ishiban.studio_roadmap_github import (
    BLOB_QUERY,
    REVISION_QUERIES,
    decode_documents,
    decode_revision,
    decode_roadmap,
)

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_resolution import RoadmapKey, RoadmapRef, RoadmapRevision
    from ishiban.storage.remote_cache import RemoteCacheStore


@dc.dataclass(frozen=True, slots=True)
class GitHubRoadmaps:
    """Read commits and text for one roadmap refresh, for example of a/b.

    ``text`` fits the ``text`` port of ``ResolutionPorts``. ``ref`` fits its
    port once it is bound to a ``RoadmapRevision``, and ``documents`` fits
    ``discover`` once ``list_documents`` handles its failures. Each call spends
    quota.
    """

    transport: GitHubAppTransport
    store: RemoteCacheStore

    async def ref(
        self, revision: RoadmapRevision, repository: str
    ) -> RoadmapRef | None:
        """Resolve a branch or release before downloading any text.

        Returns
        -------
        RoadmapRef or None
            Its name and commit, or None when the repository lacks it.
        """
        body = await self._query(repository, REVISION_QUERIES[revision])
        return decode_revision(body, repository, revision)

    async def documents(self, key: RoadmapKey) -> tuple[str, ...]:
        """List the regular files directly under ``docs`` at the keyed commit.

        Returns
        -------
        tuple
            Verified names, or none when the directory does not exist.
        """
        expression = f"{key.commit_oid}:docs"
        body = await self._query(key.repository, DIRECTORY_QUERY, expression=expression)
        return decode_documents(body, key.repository)

    async def text(self, key: RoadmapKey, path: str) -> RoadmapSource | None:
        """Read one path at the keyed commit.

        Returns
        -------
        RoadmapSource or None
            The complete text, or None when the path does not exist.
        """
        expression = f"{key.commit_oid}:{path}"
        body = await self._query(key.repository, BLOB_QUERY, expression=expression)
        blob = decode_roadmap(body, key.repository)
        return None if blob is None else RoadmapSource(path, blob.oid, blob.text)

    async def _query(self, repository: str, query: str, **variables: str) -> bytes:
        """Send one query as the repository's installation and record its cost.

        Returns
        -------
        bytes
            The undecoded response body.
        """
        owner, name = repository.split("/")
        response = await self.transport.execute_graphql(
            owner, query, variables={"owner": owner, "name": name, **variables}
        )
        await record_graphql_quota(self.store, repository, response.rate_limit)
        return response.body
