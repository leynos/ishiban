"""Workspace-local roadmap reads for the copy-only Studio page.

``Roadmaps.recent`` answers from worker memory without any effect.
``Roadmaps.refresh`` asks GitHub for the default-branch commit, then lets
``roadmap_resolution`` reuse or rebuild the stored export. Both return a
:class:`RoadmapRead`; ``studio_api`` chooses the HTTP status.
"""

import asyncio
import collections
import dataclasses as dc
import functools
import logging
import time
import typing as typ

import msgspec
from sqlalchemy import exc as sa_exc

from ishiban.cache_entries import peek_cache_entry, remember_cache_entry
from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_exporter import MapspliceExporter
from ishiban.roadmap_resolution import ResolutionPorts, RoadmapSource
from ishiban.storage.remote_cache import is_cache_damage
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_github_readers import record_graphql_quota
from ishiban.studio_roadmap_github import (
    BLOB_QUERY,
    HEAD_QUERY,
    decode_head,
    decode_roadmap,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_resolution import (
        ExporterIdentity,
        ExportOutcome,
        RoadmapKey,
    )
    from ishiban.storage.remote_cache import RemoteCacheStore

LOGGER = logging.getLogger(__name__)

_MAX_DOCUMENTS = 12
_TTL = 900
_READ_ERRORS = (
    GitHubAppError,
    TimeoutError,
    ValueError,
    msgspec.DecodeError,
    sa_exc.SQLAlchemyError,
    OSError,
)


@dc.dataclass(frozen=True, slots=True)
class RoadmapRead:
    """What a read established, for example ``RoadmapRead("missing")``.

    ``unlinked`` means the workspace has no access to the repository. The HTTP
    adapter reports it exactly like ``missing``.
    """

    status: typ.Literal["found", "missing", "unlinked", "unavailable"]
    document: dict[str, object] = dc.field(default_factory=dict)


async def or_unavailable(read: cabc.Awaitable[RoadmapRead]) -> RoadmapRead:
    """Report failed storage around a whole read, such as its access check.

    Returns
    -------
    RoadmapRead
        The read's own result, or ``unavailable`` after a storage failure.
    """
    try:
        return await read
    except sa_exc.SQLAlchemyError, OSError:
        LOGGER.warning("Studio roadmap read unavailable category=storage")
        return RoadmapRead("unavailable")


class RoadmapExporter(typ.Protocol):
    """Turn roadmap text into an export, for example with ``mapsplice``."""

    async def identity(self) -> ExporterIdentity | None:
        """Return the binary that would run, or None when there is none to use."""
        ...

    async def export(
        self, markdown: str, identity: ExporterIdentity, *, directory: pathlib.Path
    ) -> ExportOutcome:
        """Export one document, keeping temporary files under ``directory``."""
        ...


class _Document(msgspec.Struct):
    """A worker-local document with a monotonic expiry."""

    expires_at: float
    payload: dict[str, object]


class Roadmaps:
    """Bound reuse to one API worker and its configured GitHub installation."""

    def __init__(
        self,
        workspace: str,
        store: RemoteCacheStore,
        exporter: RoadmapExporter | None = None,
        *,
        clock: cabc.Callable[[], float] | None = None,
    ) -> None:
        """Keep at most twelve recent documents for this workspace."""
        self._workspace = workspace
        self._store = store
        self._exporter = exporter or MapspliceExporter()
        self._clock = time.monotonic if clock is None else clock
        self._recent: collections.OrderedDict[str, _Document] = (
            collections.OrderedDict()
        )
        self._lock = asyncio.Lock()

    def recent(self, repository: str) -> RoadmapRead | None:
        """Return a document read within the last fifteen minutes, without effects.

        Returns
        -------
        RoadmapRead or None
            The worker-local copy, or None when a refresh is due.
        """
        entry = peek_cache_entry(self._recent, repository, now=self._clock())
        if entry is None:
            return None
        return RoadmapRead("found", {**entry.payload, "freshness": "cached"})

    async def refresh(
        self, transport: GitHubAppTransport, repository: str, *, is_forced: bool
    ) -> RoadmapRead:
        """Check GitHub for a new commit, for example after selecting a/b.

        ``is_forced`` skips the worker-local copy, not the commit-keyed cache:
        an unchanged commit and binary still reuse the stored export. An
        unforced call reuses a copy that a concurrent refresh has just made.

        Returns
        -------
        RoadmapRead
            The document, a confirmed absence, or an unavailable source. A
            damaged cache raises instead, so that the caller can rebuild it.
        """
        async with self._lock:
            if not is_forced and (recent := self.recent(repository)) is not None:
                return recent
            try:
                resolved = await self._ports(transport).refresh(repository)
            except _READ_ERRORS as error:
                if is_cache_damage(error):
                    raise
                LOGGER.warning(
                    "Studio roadmap read unavailable category=%s", _category(error)
                )
                return RoadmapRead("unavailable")
            # A superseded copy must not return on the next unforced read.
            self._recent.pop(repository, None)
            if resolved.source is None:
                LOGGER.debug("Studio roadmap read outcome=absent")
                return RoadmapRead("missing")
            LOGGER.debug("Studio roadmap read outcome=%s", resolved.freshness)
            payload = self._payload(repository, resolved.source)
            if resolved.is_final:
                remember_cache_entry(
                    self._recent,
                    repository,
                    _Document(self._clock() + _TTL, payload),
                    capacity=_MAX_DOCUMENTS,
                )
            return RoadmapRead("found", {**payload, "freshness": resolved.freshness})

    def _ports(self, transport: GitHubAppTransport) -> ResolutionPorts:
        """Bind the resolution policy to this worker's adapters.

        Returns
        -------
        ResolutionPorts
            GitHub, SQLite and exporter operations for one read.
        """
        return ResolutionPorts(
            head=functools.partial(self._head, transport),
            text=functools.partial(self._text, transport),
            identify=self._exporter.identity,
            render=functools.partial(
                self._exporter.export, directory=self._store.cache_directory / "tmp"
            ),
            publications=SharedPublications(self._store),
        )

    async def _head(self, transport: GitHubAppTransport, repository: str) -> str | None:
        """Return the default-branch commit without downloading roadmap text.

        Returns
        -------
        str or None
            Commit object ID, or None for an empty repository.
        """
        owner, name = repository.split("/")
        response = await transport.execute_graphql(
            owner, HEAD_QUERY, variables={"owner": owner, "name": name}
        )
        await record_graphql_quota(self._store, repository, response.rate_limit)
        return decode_head(response.body, repository)

    async def _text(
        self, transport: GitHubAppTransport, key: RoadmapKey, path: str
    ) -> RoadmapSource | None:
        """Read one path at the keyed commit.

        Returns
        -------
        RoadmapSource or None
            The complete text, or None when the path does not exist.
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
        return None if blob is None else RoadmapSource(path, blob.oid, blob.text)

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


def _category(error: Exception) -> str:
    """Reduce a failure to a fixed label that carries no request detail.

    Returns
    -------
    str
        A GitHub category, or ``deadline``, ``storage``, ``os`` or ``protocol``.
    """
    match error:
        case GitHubAppError():
            return error.category
        case TimeoutError():
            return "deadline"
        case sa_exc.SQLAlchemyError():
            return "storage"
        case OSError():
            return "os"
        case _:
            return "protocol"
