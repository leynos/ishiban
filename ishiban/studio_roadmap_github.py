"""Typed GitHub GraphQL reads for linked repository roadmaps.

The head query is cheap: it names the default-branch commit without
downloading text, so an unchanged commit can reuse a cached export. Blob reads
then address that exact commit, so the text and the cache key cannot disagree.
``GitHubRoadmaps`` sends the queries and records the quota that each one used.
"""

import asyncio
import dataclasses as dc
import re
import typing as typ

import msgspec

from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_resolution import RoadmapRef, RoadmapRevision, RoadmapSource
from ishiban.studio_github_readers import record_graphql_quota

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_resolution import RoadmapKey
    from ishiban.storage.remote_cache import RemoteCacheStore

DIRECTORY_QUERY = """
query StudioDirectory($owner:String!, $name:String!, $expression:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object(expression:$expression) { ... on Tree { entries { name type mode } } }
  }
  rateLimit { remaining resetAt cost }
}
"""


class _Entry(msgspec.Struct):
    """A direct child of the requested directory."""

    name: str
    type: str
    mode: int | None = None


class Directory(msgspec.Struct):
    """The directory listing without file contents."""

    entries: list[_Entry]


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


class _Release(msgspec.Struct, rename="camel"):
    """GitHub's latest published release and its peeled commit."""

    tag_name: str
    tag_commit: _Commit | None


REVISION_QUERIES = {
    RoadmapRevision.HEAD: HEAD_QUERY,
    RoadmapRevision.MAIN: HEAD_QUERY.replace(
        'expression:"HEAD"', 'expression:"refs/heads/main"'
    ),
    RoadmapRevision.RELEASE: """
query RoadmapRelease($owner:String!, $name:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object:latestRelease { tagName tagCommit { oid } }
  }
  rateLimit { remaining resetAt cost }
}
""",
}


def decode_revision(
    body: bytes, repository: str, revision: RoadmapRevision
) -> RoadmapRef | None:
    """Decode one fixed selector, for example the tag behind latestRelease.

    Returns
    -------
    RoadmapRef or None
        The exact commit, or None if the requested ref is absent.

    Raises
    ------
    ValueError
        A release lacks a usable tag or commit.
    """
    if revision is not RoadmapRevision.RELEASE:
        oid = decode_head(body, repository)
        return RoadmapRef(revision.value, oid) if oid else None
    release = _object(body, repository, _Envelope[_Release])
    if release is None:
        return None
    commit = release.tag_commit
    oid = commit.oid if commit else ""
    if not release.tag_name.strip() or not _COMMIT_OID.fullmatch(oid):
        message = "Invalid roadmap release."
        raise ValueError(message)
    return RoadmapRef(release.tag_name, oid)


def decode_documents(body: bytes, repository: str) -> tuple[str, ...]:
    """Read regular files from a verified directory, excluding links and trees.

    Returns
    -------
    tuple
        Direct filenames without path prefixes, for example design.md.
    """
    directory = _object(body, repository, _Envelope[Directory])
    if directory is None:
        return ()
    return tuple(
        item.name
        for item in directory.entries
        if item.type == "blob" and item.mode in {0o100644, 0o100755}
    )


@dc.dataclass(frozen=True, slots=True)
class GitHubRoadmaps:
    """Read commits and text for one roadmap refresh, for example of a/b.

    ``text`` and ``documents`` fit the ``text`` and ``discover`` ports of
    ``ResolutionPorts``. ``ref`` fits its port once it is bound to a
    ``RoadmapRevision``. Each call spends quota.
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

    async def documents(self, key: RoadmapKey) -> tuple[str, ...] | None:
        """Keep optional discovery failures independent of the roadmap export.

        Returns
        -------
        tuple or None
            Verified names or a retryable gap, for example after a timeout.
        """
        expression = f"{key.commit_oid}:docs"
        try:
            async with asyncio.timeout(5):
                body = await self._query(
                    key.repository, DIRECTORY_QUERY, expression=expression
                )
                return decode_documents(body, key.repository)
        except GitHubAppError, TimeoutError, ValueError, msgspec.DecodeError:
            return None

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
