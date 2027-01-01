"""Workspace-local roadmap reads for the copy-only Studio page.

``CachedRoadmaps.recent`` answers from the shared cache without a GitHub request.
``RoadmapRefresher.refresh`` asks GitHub for the commit behind a branch or release,
then lets ``roadmap_resolution`` reuse or rebuild the stored export. Both return a
:class:`RoadmapRead`; ``studio_api`` chooses the HTTP status. The collector
calls ``RoadmapRefresher.collect`` to keep the shared cache warm. This module
bounds document discovery and maps listing failures to retryable results.
The cached reader applies the same filename policy to both fresh and stored
sources when shaping the browser response. It receives its adapters from
``studio_config.compose_roadmaps``, and ``studio_roadmap_results`` shapes the
outcome.
"""

import asyncio
import logging
import typing as typ

import msgspec
from sqlalchemy import exc as sa_exc

from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_collection import RECHECK_SECONDS
from ishiban.roadmap_document_policy import default_documents
from ishiban.roadmap_resolution import (
    ListingState,
    Resolution,
    ResolutionPorts,
    RoadmapRevision,
)
from ishiban.storage.remote_cache import is_cache_damage
from ishiban.studio_roadmap_results import (
    RoadmapRead,
    browser_document,
    failure_category,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_resolution import ExporterIdentity, Publications, RoadmapKey
    from ishiban.storage.remote_cache_privacy import RoadmapCopy

LOGGER = logging.getLogger(__name__)

_READ_ERRORS = (
    GitHubAppError,
    TimeoutError,
    ValueError,
    msgspec.DecodeError,
    sa_exc.SQLAlchemyError,
    OSError,
)


async def list_documents(
    read: cabc.Callable[[RoadmapKey], cabc.Awaitable[tuple[str, ...]]],
    key: RoadmapKey,
    *,
    deadline_seconds: float,
) -> tuple[str, ...] | typ.Literal[ListingState.FAILED]:
    """Keep a failed document listing from failing its roadmap.

    ``read`` is ``GitHubRoadmaps.documents`` in production.

    Returns
    -------
    tuple or ListingState.FAILED
        The names found, or FAILED after a failure that a later check may retry.
        A damaged cache raises instead, so that the caller can rebuild it.
    """
    try:
        async with asyncio.timeout(deadline_seconds):
            names = await read(key)
    except _READ_ERRORS as error:
        if is_cache_damage(error):
            raise
        LOGGER.warning(
            "Studio document listing unavailable category=%s", failure_category(error)
        )
        return ListingState.FAILED
    LOGGER.debug("Studio document listing outcome=%s", "found" if names else "absent")
    return names


async def or_unavailable(read: cabc.Awaitable[RoadmapRead]) -> RoadmapRead:
    """Report failed storage around a whole read, such as its access check.

    Returns
    -------
    RoadmapRead
        The read's own result, or ``unavailable`` after a storage failure.
    """
    try:
        return await read
    except (sa_exc.SQLAlchemyError, OSError) as error:
        return _unavailable(error)


class CachedRoadmaps:
    """Answer from the cache that the collector also fills, without GitHub."""

    def __init__(
        self,
        workspace: str,
        identify: cabc.Callable[[], cabc.Awaitable[ExporterIdentity | None]],
        begin_read: cabc.Callable[[str], RoadmapCopy],
        publications: cabc.Callable[[RoadmapRevision], Publications],
    ) -> None:
        """Bind the exporter's identity and the shared cache for this workspace.

        ``publications`` returns the stored exports of one revision.
        """
        self._workspace = workspace
        self.begin_read = begin_read
        self._identify = identify
        self._publications = publications

    async def recent(
        self, repository: str, revision: RoadmapRevision
    ) -> RoadmapRead | None:
        """Return a result checked within fifteen minutes, without calling GitHub.

        This hashes the exporter on first use and reads the cache file, but
        writes nothing. A release is always due, because its tag can move.

        Returns
        -------
        RoadmapRead or None
            The shared copy or its confirmed absence, or None when a refresh is
            due. An unreadable cache reports ``unavailable``. A damaged one
            raises, so that the caller can rebuild it.
        """
        if not revision.is_answered_by_commit:
            return None
        pending = self.begin_read(repository)
        try:
            exporter = await self._identify()
            digest = None if exporter is None else exporter.sha256
            cached = await self._publications(revision).recent(
                repository, digest, RECHECK_SECONDS
            )
        except _READ_ERRORS as error:
            if is_cache_damage(error):
                raise
            return _unavailable(error, revision)
        if pending.is_revoked:
            return RoadmapRead("unavailable")
        if cached is None:
            return None
        resolved = Resolution(cached.source, "cached", ref=cached.ref)
        return self.describe(repository, revision, resolved)

    def describe(
        self, repository: str, revision: RoadmapRevision, resolved: Resolution
    ) -> RoadmapRead:
        """Describe one resolution to the browser.

        Returns
        -------
        RoadmapRead
            The document with its revision and commit, or a missing roadmap.
        """
        if resolved.source is None or resolved.ref is None:
            LOGGER.debug(
                "Studio roadmap read outcome=absent revision=%s", revision.value
            )
            return RoadmapRead("missing")
        LOGGER.debug(
            "Studio roadmap read outcome=%s revision=%s",
            resolved.freshness,
            revision.value,
        )
        document = browser_document(self._workspace, repository, resolved.source) | {
            "revision": revision.value,
            "refName": resolved.ref.name,
            "commitOid": resolved.ref.oid,
            "freshness": resolved.freshness,
        }
        if revision is RoadmapRevision.HEAD:
            names = resolved.source.documents
            document["documents"] = (
                default_documents(names) if isinstance(names, tuple) else None
            )
        return RoadmapRead("found", document)


class RoadmapRefresher:
    """Check GitHub for one worker, one repository at a time."""

    def __init__(
        self,
        cached: CachedRoadmaps,
        ports: cabc.Callable[
            [GitHubAppTransport, RoadmapRevision, RoadmapCopy], ResolutionPorts
        ],
    ) -> None:
        """Bind the cache query and the adapters of each check.

        ``ports`` binds a transport and a revision to a check that starts when
        it is called, so a slow check cannot overwrite the result of a later
        one.
        """
        self.cached = cached
        self._ports = ports
        self._lock = asyncio.Lock()

    async def refresh(
        self,
        transport: GitHubAppTransport,
        repository: str,
        *,
        is_forced: bool,
        revision: RoadmapRevision,
    ) -> RoadmapRead:
        """Check GitHub for a new commit, for example after selecting a/b.

        ``is_forced`` skips the fifteen-minute reuse, not the commit-keyed one:
        an unchanged commit and binary still reuse the stored export. An
        unforced call reuses a copy that a concurrent refresh has just made.
        Each revision keeps its own copy, so a release cannot answer for
        ``main``.

        Returns
        -------
        RoadmapRead
            The document, a confirmed absence, or an unavailable source. A
            damaged cache raises instead, so that the caller can rebuild it.
        """
        pending = self.cached.begin_read(repository)
        async with self._lock:
            if pending.is_revoked:
                return RoadmapRead("unavailable")
            recent = (
                None if is_forced else await self.cached.recent(repository, revision)
            )
            if recent is not None:
                return recent
            return await self._resolve(transport, repository, revision, pending)

    async def _resolve(
        self,
        transport: GitHubAppTransport,
        repository: str,
        revision: RoadmapRevision,
        pending: RoadmapCopy,
    ) -> RoadmapRead:
        """Resolve a cache miss under the worker lock and recheck access.

        Returns
        -------
        RoadmapRead
            For example, a purge during download makes the result unavailable.
        """
        try:
            resolved = await self._ports(transport, revision, pending).refresh(
                repository
            )
        except _READ_ERRORS as error:
            if is_cache_damage(error):
                raise
            return _unavailable(error, revision)
        if pending.is_revoked:
            return RoadmapRead("unavailable")
        return self.cached.describe(repository, revision, resolved)

    async def collect(self, transport: GitHubAppTransport, repository: str) -> bool:
        """Check the default branch for the collector, even if a copy is recent.

        A failed read raises, so the collector can log it and keep its cursor.

        Returns
        -------
        bool
            False for an export that a retry could improve.
        """
        pending = self.cached.begin_read(repository)
        async with self._lock:
            if pending.is_revoked:
                return False
            resolved = await self._ports(
                transport, RoadmapRevision.HEAD, pending
            ).refresh(repository)
        return resolved.is_final and not pending.is_revoked


def _unavailable(
    error: Exception, revision: RoadmapRevision | None = None
) -> RoadmapRead:
    """Record why a read failed without disclosing its detail.

    ``revision`` is absent when storage fails outside a revision's own read,
    for example in the access check.

    Returns
    -------
    RoadmapRead
        An ``unavailable`` result, which the browser may retry.
    """
    category = failure_category(error)
    if revision is None:
        LOGGER.warning("Studio roadmap read unavailable category=%s", category)
    else:
        LOGGER.warning(
            "Studio roadmap read unavailable category=%s revision=%s",
            category,
            revision.value,
        )
    return RoadmapRead("unavailable")
