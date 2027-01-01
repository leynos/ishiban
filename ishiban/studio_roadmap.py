"""Workspace-local roadmap reads for the copy-only Studio page.

``Roadmaps.recent`` answers from the shared cache without a GitHub request.
``Roadmaps.refresh`` asks GitHub for the commit behind a branch or release, then lets
``roadmap_resolution`` reuse or rebuild the stored export. Both return a
:class:`RoadmapRead`; ``studio_api`` chooses the HTTP status. The collector
calls ``Roadmaps.collect`` to keep the shared cache warm.
The same reader owns reuse, locking, logging and
the deadline for discovering documents at the verified commit. It maps a
failed listing to ListingState.FAILED so the roadmap remains readable. Both
cached and refreshed browser documents use the same filename policy.
``studio_roadmap_github`` reads GitHub and
``studio_roadmap_results`` shapes the outcome.
"""

import asyncio
import functools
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
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_roadmap_github import GitHubRoadmaps
from ishiban.studio_roadmap_results import (
    RoadmapRead,
    browser_document,
    failure_category,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_exporter import RoadmapExporter
    from ishiban.roadmap_resolution import RoadmapKey
    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.storage.remote_cache_privacy import RoadmapCopy

LOGGER = logging.getLogger(__name__)
LISTING_SECONDS = 5.0

_READ_ERRORS = (
    GitHubAppError,
    TimeoutError,
    ValueError,
    msgspec.DecodeError,
    sa_exc.SQLAlchemyError,
    OSError,
)


async def list_documents(
    github: GitHubRoadmaps, key: RoadmapKey, *, deadline_seconds: float
) -> tuple[str, ...] | typ.Literal[ListingState.FAILED]:
    """Keep a failed document listing from failing its roadmap.

    Returns
    -------
    tuple or ListingState.FAILED
        The names found, or FAILED after a failure that a later check may retry.
        A damaged cache raises instead, so that the caller can rebuild it.
    """
    try:
        async with asyncio.timeout(deadline_seconds):
            names = await github.documents(key)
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


class Roadmaps:
    """Read linked roadmaps through the cache that the collector also fills."""

    def __init__(
        self,
        workspace: str,
        store: RemoteCacheStore,
        exporter: RoadmapExporter,
        *,
        clock: cabc.Callable[[], str] | None = None,
    ) -> None:
        """Bind the shared cache and exporter for this workspace.

        ``clock`` returns the ISO 8601 UTC time at which each check starts. It
        defaults to the cache's own clock.
        """
        self._workspace = workspace
        self._store = store
        self._exporter = exporter
        self._clock = clock or store.clock.now_iso
        self._lock = asyncio.Lock()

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
        pending = self._store.roadmap_access.begin_roadmap_read(repository)
        try:
            exporter = await self._exporter.identity()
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
        return self._read(repository, revision, resolved)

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
        pending = self._store.roadmap_access.begin_roadmap_read(repository)
        async with self._lock:
            if pending.is_revoked:
                return RoadmapRead("unavailable")
            recent = None if is_forced else await self.recent(repository, revision)
            if recent is not None:
                return recent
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
        return self._read(repository, revision, resolved)

    async def collect(self, transport: GitHubAppTransport, repository: str) -> bool:
        """Check the default branch for the collector, even if a copy is recent.

        A failed read raises, so the collector can log it and keep its cursor.

        Returns
        -------
        bool
            False for an export that a retry could improve.
        """
        pending = self._store.roadmap_access.begin_roadmap_read(repository)
        async with self._lock:
            if pending.is_revoked:
                return False
            resolved = await self._ports(
                transport, RoadmapRevision.HEAD, pending
            ).refresh(repository)
        return resolved.is_final and not pending.is_revoked

    def _publications(
        self, revision: RoadmapRevision, pending: RoadmapCopy | None = None
    ) -> SharedPublications:
        """Bind the shared rows of one revision to a check starting now.

        Returns
        -------
        SharedPublications
            Storage that cannot overwrite the result of a later check.
        """
        return SharedPublications(self._store, self._clock(), revision, pending)

    def _read(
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

    def _ports(
        self,
        transport: GitHubAppTransport,
        revision: RoadmapRevision,
        pending: RoadmapCopy,
    ) -> ResolutionPorts:
        """Bind the resolution policy to this worker's adapters.

        Returns
        -------
        ResolutionPorts
            GitHub, SQLite and exporter operations for one read.
        """
        github = GitHubRoadmaps(transport, self._store)
        return ResolutionPorts(
            ref=functools.partial(github.ref, revision),
            text=github.text,
            identify=self._exporter.identity,
            render=functools.partial(
                self._exporter.export, directory=self._store.cache_directory / "tmp"
            ),
            publications=self._publications(revision, pending),
            discover=functools.partial(
                list_documents, github, deadline_seconds=LISTING_SECONDS
            )
            if revision is RoadmapRevision.HEAD
            else None,
        )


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
