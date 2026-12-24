"""Workspace-local roadmap reads for the copy-only Studio page.

``Roadmaps.recent`` answers from worker memory without any effect.
``Roadmaps.refresh`` asks GitHub for the commit behind a branch or release, then lets
``roadmap_resolution`` reuse or rebuild the stored export. Both return a
:class:`RoadmapRead`; ``studio_api`` chooses the HTTP status. This module owns
only reuse, locking and logging. ``studio_roadmap_github`` reads GitHub and
``studio_roadmap_results`` shapes the outcome.
"""

import asyncio
import collections
import functools
import logging
import time
import typing as typ

import msgspec
from sqlalchemy import exc as sa_exc

from ishiban.cache_entries import peek_cache_entry, remember_cache_entry
from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_resolution import ResolutionPorts, RoadmapRevision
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
    from ishiban.roadmap_resolution import Resolution
    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.storage.remote_cache_privacy import RoadmapCopy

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


class Roadmaps:
    """Bound reuse to one API worker and its configured GitHub installation."""

    def __init__(
        self,
        workspace: str,
        store: RemoteCacheStore,
        exporter: RoadmapExporter,
        *,
        clock: cabc.Callable[[], float] | None = None,
    ) -> None:
        """Keep at most twelve recent documents for this workspace."""
        self._workspace = workspace
        self._store = store
        self._exporter = exporter
        self._clock = time.monotonic if clock is None else clock
        self._recent: collections.OrderedDict[
            tuple[str, RoadmapRevision], RoadmapCopy
        ] = collections.OrderedDict()
        self._lock = asyncio.Lock()

    def recent(
        self, repository: str, revision: RoadmapRevision = RoadmapRevision.HEAD
    ) -> RoadmapRead | None:
        """Return a document read within the last fifteen minutes, without effects.

        Returns
        -------
        RoadmapRead or None
            The worker-local copy, or None when a refresh is due.
        """
        entry = peek_cache_entry(
            self._recent, (repository, revision), now=self._clock()
        )
        if entry is None or entry.payload is None:
            return None
        return RoadmapRead("found", {**entry.payload, "freshness": "cached"})

    async def refresh(
        self,
        transport: GitHubAppTransport,
        repository: str,
        *,
        is_forced: bool,
        revision: RoadmapRevision = RoadmapRevision.HEAD,
    ) -> RoadmapRead:
        """Check GitHub for a new commit, for example after selecting a/b.

        Each revision keeps its own worker-local copy, so a release cannot
        answer for ``main``.

        ``is_forced`` skips the worker-local copy, not the commit-keyed cache:
        an unchanged commit and binary still reuse the stored export. An
        unforced call reuses a copy that a concurrent refresh has just made.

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
            if (
                not is_forced
                and (recent := self.recent(repository, revision)) is not None
            ):
                return recent
            # Even a failed download can follow a confirmed change of commit.
            self._recent.pop((repository, revision), None)
            try:
                resolved = await self._ports(transport, revision, pending).refresh(
                    repository
                )
            except _READ_ERRORS as error:
                if is_cache_damage(error):
                    raise
                LOGGER.warning(
                    "Studio roadmap read unavailable category=%s revision=%s",
                    failure_category(error),
                    revision.value,
                )
                return RoadmapRead("unavailable")
            return self._finish(pending, resolved, revision)

    def _finish(
        self, pending: RoadmapCopy, resolved: Resolution, revision: RoadmapRevision
    ) -> RoadmapRead:
        """Check access after the last await and publish without yielding again.

        Returns
        -------
        RoadmapRead
            For example, an unavailable result if access ended during export.
        """
        repository = pending.repository
        if pending.is_revoked:
            return RoadmapRead("unavailable")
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
        payload = browser_document(self._workspace, repository, resolved.source) | {
            "revision": revision.value,
            "refName": resolved.ref.name,
            "commitOid": resolved.ref.oid,
        }
        if resolved.is_final:
            pending.expires_at = self._clock() + _TTL
            pending.payload = payload
            remember_cache_entry(
                self._recent,
                (repository, revision),
                pending,
                capacity=_MAX_DOCUMENTS,
            )
        return RoadmapRead("found", {**payload, "freshness": resolved.freshness})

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
            publications=SharedPublications(self._store, pending),
        )
