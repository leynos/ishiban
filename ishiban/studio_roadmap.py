"""Workspace-local roadmap reads for the copy-only Studio page."""

import asyncio
import collections
import tempfile
import time
import typing as typ

import msgspec

from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry
from ishiban.github_app_config import GitHubAppError
from ishiban.lody import read_json_object
from ishiban.protocol import ProtocolError
from ishiban.studio_github_readers import record_graphql_quota
from ishiban.studio_responses import StudioResponse

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.storage.remote_cache import RemoteCacheStore

_QUERY = """
query Roadmap($owner:String!, $name:String!, $expression:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object(expression:$expression) { ... on Blob { oid byteSize isTruncated text } }
  }
  rateLimit { remaining resetAt cost }
}
"""
_MAX_BYTES = 1024 * 1024
_MAX_DOCUMENTS = 12
_TTL = 900
_FORMAT_VERSION = 2


class _Blob(msgspec.Struct, rename="camel"):
    """A complete GitHub text blob, for example HEAD:docs/roadmap.md."""

    oid: str
    byte_size: int
    is_truncated: bool
    text: str


class _Repository(msgspec.Struct, rename="camel"):
    """Bind the blob to its canonical repository."""

    name_with_owner: str
    object: _Blob | None


class _Data(msgspec.Struct):
    """Require a repository even on HTTP success."""

    repository: _Repository


class _Envelope(msgspec.Struct):
    """Reject partial GraphQL responses."""

    data: _Data
    errors: list[object] | None = None


def decode_roadmap(body: bytes, repository: str) -> _Blob | None:
    """Return a verified blob or None for a missing path such as roadmap.md.

    Returns
    -------
    _Blob or None
        Validated source when present.

    Raises
    ------
    ValueError
        For foreign, malformed, truncated or oversized evidence.
    """
    result = msgspec.json.decode(body, type=_Envelope)
    repo = result.data.repository
    if result.errors or repo.name_with_owner.lower() != repository:
        message = "Invalid roadmap response."
        raise ValueError(message)
    return _validated_blob(repo.object) if repo.object is not None else None


def _validated_blob(blob: _Blob) -> _Blob:
    """Require complete, bounded text when a roadmap path exists.

    Returns
    -------
    _Blob
        Complete roadmap text for a present path.

    Raises
    ------
    ValueError
        If the returned text is truncated, oversized, or inconsistent.
    """
    incomplete = blob.is_truncated or blob.byte_size != len(blob.text.encode())
    if incomplete or blob.byte_size > _MAX_BYTES:
        message = "Incomplete roadmap."
        raise ValueError(message)
    return blob


class _Document(msgspec.Struct):
    """A worker-local document with a monotonic expiry."""

    expires_at: float
    payload: dict[str, object]


class Roadmaps:
    """Bound reuse to one API worker and its configured GitHub installation."""

    def __init__(self, workspace: str, store: RemoteCacheStore) -> None:
        """Keep at most twelve recent documents for this workspace."""
        self._workspace = workspace
        self._store = store
        self._recent: collections.OrderedDict[str, _Document] = (
            collections.OrderedDict()
        )
        self._lock = asyncio.Lock()

    async def read(
        self, transport: GitHubAppTransport, repository: str, *, refresh: bool
    ) -> StudioResponse:
        """Return a linked roadmap, for example after selecting leynos/mapsplice.

        Returns
        -------
        StudioResponse
            Document or a fixed error status.
        """
        async with self._lock:
            cached = fresh_cache_entry(self._recent, repository, now=time.monotonic())
            if cached and not refresh:
                return StudioResponse({**cached.payload, "freshness": "cached"})
            try:
                document = await self._fetch(transport, repository)
            except GitHubAppError, TimeoutError, ValueError, msgspec.DecodeError:
                return StudioResponse({}, status_code=503)
            if document is None:
                self._recent.pop(repository, None)
                return StudioResponse({}, status_code=404)
            document["export"] = await self.export_markdown(str(document["markdown"]))
            remember_cache_entry(
                self._recent,
                repository,
                _Document(time.monotonic() + _TTL, document),
                capacity=_MAX_DOCUMENTS,
            )
            return StudioResponse({**document, "freshness": "refreshed"})

    async def _fetch(
        self, transport: GitHubAppTransport, repository: str
    ) -> dict[str, object] | None:
        """Return the first available path, preferring docs over root.

        Returns
        -------
        dict or None
            First available roadmap.
        """
        owner, name = repository.split("/")
        for path in ("docs/roadmap.md", "roadmap.md"):
            response = await transport.execute_graphql(
                owner,
                _QUERY,
                variables={"owner": owner, "name": name, "expression": f"HEAD:{path}"},
            )
            await record_graphql_quota(self._store, repository, response.rate_limit)
            blob = decode_roadmap(response.body, repository)
            if blob is not None:
                return {
                    "repository": repository,
                    "workspaceId": self._workspace,
                    "path": path,
                    "oid": blob.oid,
                    "markdown": blob.text,
                }
        return None

    async def export_markdown(self, markdown: str) -> dict[str, object] | None:
        """Parse one bounded blob, for example docs/roadmap.md from HEAD.

        Returns
        -------
        dict or None
            Mapsplice version 2 or None to keep the Markdown fallback usable.
        """
        directory = self._store.cache_directory / "tmp"
        try:
            directory.mkdir(mode=0o700, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=directory, suffix=".md") as source:
                source.write(markdown.encode())
                source.flush()
                raw = await read_json_object(
                    ("mapsplice", "export", "--format", "json", source.name),
                    max_bytes=4 * _MAX_BYTES,
                    deadline_seconds=10,
                )
            result = msgspec.json.decode(raw, type=dict[str, object])
        except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
            return None
        if result.get("format_version") != _FORMAT_VERSION:
            return None
        return result if isinstance(result.get("phases"), list) else None
