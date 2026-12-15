"""Workspace-local roadmap reads for the copy-only Studio page.

A read first asks GitHub for the default-branch commit, which costs no text.
The export is reused while that commit and the ``mapsplice`` binary digest are
unchanged; otherwise the text at that exact commit is fetched and exported
again. A worker-local copy spares even the commit check for fifteen minutes.
"""

import asyncio
import collections
import time
import typing as typ

import msgspec

from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry
from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_exporter import UNAVAILABLE, MapspliceExporter
from ishiban.storage.remote_cache_roadmaps import (
    RoadmapKey,
    RoadmapSource,
    read_cached_roadmap,
    write_cached_roadmap,
)
from ishiban.studio_github_readers import record_graphql_quota
from ishiban.studio_responses import StudioResponse
from ishiban.studio_roadmap_github import (
    BLOB_QUERY,
    REVISION_QUERIES,
    Blob,
    RoadmapRef,
    decode_revision,
    decode_roadmap,
)

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.storage.remote_cache import RemoteCacheStore

_MAX_DOCUMENTS = 12
_TTL = 900
_PATHS = ("docs/roadmap.md", "roadmap.md")


class _Document(msgspec.Struct):
    """A worker-local document with a monotonic expiry."""

    expires_at: float
    payload: dict[str, object]


class _Resolved(typ.NamedTuple):
    """A source and how it was obtained, for example ``"revalidated"``."""

    source: RoadmapSource | None
    freshness: str
    ref: RoadmapRef | None


class Roadmaps:
    """Bound reuse to one API worker and its configured GitHub installation."""

    def __init__(
        self,
        workspace: str,
        store: RemoteCacheStore,
        exporter: MapspliceExporter | None = None,
    ) -> None:
        """Keep at most twelve recent documents for this workspace."""
        self._workspace = workspace
        self._store = store
        self._exporter = exporter or MapspliceExporter()
        self._recent: collections.OrderedDict[tuple[str, str], _Document] = (
            collections.OrderedDict()
        )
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

        ``refresh`` skips the worker-local copy, not the commit-keyed cache: an
        unchanged commit and binary still reuse the stored export.

        Returns
        -------
        StudioResponse
            Document or a fixed error status.
        """
        cache_key = (repository, revision)
        async with self._lock:
            cached = fresh_cache_entry(self._recent, cache_key, now=time.monotonic())
            if cached and not refresh:
                return StudioResponse({**cached.payload, "freshness": "cached"})
            try:
                resolved = await self._resolve(transport, repository, revision)
            except GitHubAppError, TimeoutError, ValueError, msgspec.DecodeError:
                return StudioResponse({}, status_code=503)
            if resolved.source is None or resolved.ref is None:
                self._recent.pop(cache_key, None)
                return StudioResponse({}, status_code=404)
            payload = self._payload(repository, resolved.source)
            payload.update(
                revision=revision, refName=resolved.ref.name, commitOid=resolved.ref.oid
            )
            remember_cache_entry(
                self._recent,
                cache_key,
                _Document(time.monotonic() + _TTL, payload),
                capacity=_MAX_DOCUMENTS,
            )
            return StudioResponse({**payload, "freshness": resolved.freshness})

    async def _resolve(
        self, transport: GitHubAppTransport, repository: str, revision: str
    ) -> _Resolved:
        """Reuse the export for the current commit and binary, or rebuild it.

        Returns
        -------
        _Resolved
            The roadmap, or None when the commit has none.
        """
        ref = await self._revision(transport, repository, revision)
        if ref is None:
            return _Resolved(None, "refreshed", None)
        digest, binary = await self._exporter.identity()
        key = RoadmapKey(repository, ref.oid, digest)
        hit = await read_cached_roadmap(self._store, key)
        if hit is not None:
            return _Resolved(hit.source, "revalidated", ref)
        source, is_final = await self._build(transport, key, binary)
        if is_final:
            await write_cached_roadmap(self._store, key, source)
        return _Resolved(source, "refreshed", ref)

    async def _build(
        self, transport: GitHubAppTransport, key: RoadmapKey, binary: str | None
    ) -> tuple[RoadmapSource | None, bool]:
        """Fetch the text at the keyed commit and export it with ``binary``.

        Returns
        -------
        tuple
            The source and whether a retry with this key would give the same.
        """
        found = await self._fetch(transport, key)
        if found is None:
            return None, True
        path, blob = found
        if binary is None or key.exporter_sha256 == UNAVAILABLE:
            return RoadmapSource(path, blob.oid, blob.text, None), True
        outcome = await self._exporter.export(
            blob.text, binary, self._store.cache_directory / "tmp"
        )
        source = RoadmapSource(path, blob.oid, blob.text, outcome.export)
        return source, outcome.is_final

    async def _revision(
        self, transport: GitHubAppTransport, repository: str, revision: str
    ) -> RoadmapRef | None:
        """Resolve a branch or release before downloading any text.

        Returns
        -------
        str or None
            Commit object ID, or None for an empty repository.
        """
        owner, name = repository.split("/")
        response = await transport.execute_graphql(
            owner, REVISION_QUERIES[revision], variables={"owner": owner, "name": name}
        )
        await record_graphql_quota(self._store, repository, response.rate_limit)
        return decode_revision(response.body, repository, revision)

    async def _fetch(
        self, transport: GitHubAppTransport, key: RoadmapKey
    ) -> tuple[str, Blob] | None:
        """Return the first available path at the commit, preferring docs.

        Returns
        -------
        tuple or None
            Path and verified blob.
        """
        owner, name = key.repository.split("/")
        for path in _PATHS:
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
            if blob is not None:
                return path, blob
        return None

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
