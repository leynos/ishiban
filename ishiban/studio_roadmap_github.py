"""Typed GitHub GraphQL reads for linked repository roadmaps.

The head query is cheap: it names the default-branch commit without
downloading text, so an unchanged commit can reuse a cached export. Blob reads
then address that exact commit, so the text and the cache key cannot disagree.
``GitHubRoadmaps`` sends both queries and records the quota that each one used.
"""

import dataclasses as dc
import re
import typing as typ

import msgspec

from ishiban.roadmap_resolution import RoadmapSource
from ishiban.studio_github_readers import record_graphql_quota

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_resolution import RoadmapKey
    from ishiban.storage.remote_cache import RemoteCacheStore

HEAD_QUERY = """
query RoadmapHead($owner:String!, $name:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object(expression:"HEAD") { oid }
  }
  rateLimit { remaining resetAt cost }
}
"""
BLOB_QUERY = """
query Roadmap($owner:String!, $name:String!, $expression:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object(expression:$expression) { ... on Blob { oid byteSize isTruncated text } }
  }
  rateLimit { remaining resetAt cost }
}
"""
MAX_BYTES = 1024 * 1024
_COMMIT_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class Blob(msgspec.Struct, rename="camel"):
    """A complete GitHub text blob, for example <commit>:docs/roadmap.md."""

    oid: str
    byte_size: int
    is_truncated: bool
    text: str


class _Commit(msgspec.Struct):
    """The object HEAD names on the default branch."""

    oid: str


class _Repository[Item](msgspec.Struct, rename="camel"):
    """Bind the object to its canonical repository."""

    name_with_owner: str
    object: Item | None


class _Data[Item](msgspec.Struct):
    """Require a repository even on HTTP success."""

    repository: _Repository[Item]


class _Envelope[Item](msgspec.Struct):
    """Reject partial GraphQL responses."""

    data: _Data[Item]
    errors: list[object] | None = None


def decode_head(body: bytes, repository: str) -> str | None:
    """Return the default-branch commit, or None for an empty repository.

    Returns
    -------
    str or None
        Full hexadecimal commit object ID.

    Raises
    ------
    ValueError
        For foreign, malformed or partial evidence.
    """
    commit = _object(body, repository, _Envelope[_Commit])
    if commit is not None and not _COMMIT_OID.fullmatch(commit.oid):
        message = "Invalid roadmap commit."
        raise ValueError(message)
    return None if commit is None else commit.oid


def decode_roadmap(body: bytes, repository: str) -> Blob | None:
    """Return a verified blob or None for a missing path such as roadmap.md.

    Returns
    -------
    Blob or None
        Validated source when present.

    Raises
    ------
    ValueError
        For foreign, malformed, truncated or oversized evidence.
    """
    blob = _object(body, repository, _Envelope[Blob])
    if blob is None:
        return None
    incomplete = blob.is_truncated or blob.byte_size != len(blob.text.encode())
    if incomplete or blob.byte_size > MAX_BYTES:
        message = "Incomplete roadmap."
        raise ValueError(message)
    return blob


def _object[Item](
    body: bytes, repository: str, envelope: type[_Envelope[Item]]
) -> Item | None:
    """Decode one repository object after checking the response belongs here.

    Returns
    -------
    Item or None
        The requested object when GitHub found one.

    Raises
    ------
    ValueError
        For a foreign repository or a response carrying errors.
    """
    result = msgspec.json.decode(body, type=envelope)
    repo = result.data.repository
    if result.errors or repo.name_with_owner.lower() != repository:
        message = "Invalid roadmap response."
        raise ValueError(message)
    return repo.object


@dc.dataclass(frozen=True, slots=True)
class GitHubRoadmaps:
    """Read commits and text for one roadmap refresh, for example of a/b.

    ``head`` and ``text`` fit the ports of the same names in
    ``ResolutionPorts``. Each call spends GraphQL quota.
    """

    transport: GitHubAppTransport
    store: RemoteCacheStore

    async def head(self, repository: str) -> str | None:
        """Return the default-branch commit without downloading roadmap text.

        Returns
        -------
        str or None
            Commit object ID, or None for an empty repository.
        """
        return decode_head(await self._query(repository, HEAD_QUERY), repository)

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
