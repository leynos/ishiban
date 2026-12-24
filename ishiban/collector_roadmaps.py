"""Publish linked roadmaps in the background for the lifetime of a collector.

The worker shares the Studio cache directory with the API. It refreshes the
cached links and access, publishes exports and rebuilds a damaged file, but it
never writes to GitHub, Lody or the observation journal. Its event cursor
is private to this process, so a restart always rechecks the current head.
``cli.collect_workspace`` enters ``roadmap_worker`` once as a workspace
companion, outside the observer's reconnect loop.

Discovery and cache recovery share this loop because replacing the cache
invalidates the checkpoints that drive the next discovery pass. The worker
clears them before trusting another access decision.
"""

import asyncio
import contextlib
import dataclasses as dc
import functools
import time
import typing as typ

import msgspec
from sqlalchemy.exc import SQLAlchemyError

from ishiban import diagnostics
from ishiban.github_app_config import GitHubAppError
from ishiban.repository_access import Discovery
from ishiban.roadmap_collection import RoadmapCollection
from ishiban.roadmap_events import RepositoryEvents
from ishiban.storage.remote_cache import is_cache_damage
from ishiban.studio_config import StudioServiceConfig, compose_roadmaps
from ishiban.studio_github import parse_repo_slug
from ishiban.studio_roadmap_results import failure_category
from ishiban.studio_service import StudioService
from ishiban.task_ownership import cancel_and_reap, observed_task

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.repository_access import LinkedRepositories
    from ishiban.storage import Store
    from ishiban.storage.remote_cache import RemoteCacheStore

LOGGER = diagnostics.get_logger("ishiban.collector_roadmaps")
_FAILURES = (GitHubAppError, ValueError, OSError, SQLAlchemyError, msgspec.DecodeError)


@dc.dataclass(frozen=True, slots=True)
class RoadmapSchedule:
    """Supply the worker's time, for example a fake clock in a test."""

    clock: cabc.Callable[[], float] = time.monotonic
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep
    pause_seconds: float = 300


_SCHEDULE = RoadmapSchedule()


class RoadmapDiscovery(typ.Protocol):
    """Expose only discovery, cache lifetime and recovery to a collection pass."""

    @property
    def cache(self) -> RemoteCacheStore:
        """The cache whose engine identifies the current file."""
        ...

    async def initialize(self) -> None:
        """Open the disposable cache before discovery."""
        ...

    def discover_repositories(self) -> cabc.Awaitable[LinkedRepositories]:
        """Check workspace membership and installation access."""
        ...

    async def rebuild_cache(self, damaged: AsyncEngine) -> None:
        """Replace the cache if it still uses the damaged engine."""
        ...

    async def close(self) -> None:
        """Release the cache and any owned clients."""
        ...


async def collect_pass(
    studio: RoadmapDiscovery,
    collection: RoadmapCollection,
    clock: cabc.Callable[[], float],
) -> None:
    """Check linked repositories, once more if the cache file was replaced.

    ``clock`` supplies the seconds that date each checkpoint. A rebuilt cache
    has no exports, so the second attempt publishes each roadmap again. If the
    file is replaced then too, the next pass starts from the empty cache.
    """
    for _attempt in range(2):
        await studio.initialize()
        engine = studio.cache.engine
        try:
            if await _check_linked(studio, collection, clock):
                return
        finally:
            # Discovery can replace the file too, and a rebuild can itself fail.
            if not studio.cache.is_open_on(engine):
                _retire(collection, lambda _: True)


def _retire(
    collection: RoadmapCollection, has_lost: cabc.Callable[[str], bool]
) -> None:
    """Forget lost repositories and record how many, but never which."""
    count = collection.retire(has_lost)
    if count:
        LOGGER.info(f"Roadmap repositories retired count={count}")


async def _check_linked(
    studio: RoadmapDiscovery,
    collection: RoadmapCollection,
    clock: cabc.Callable[[], float],
) -> bool:
    """Check linked repositories serially so exports cannot exhaust the host.

    An incomplete discovery skips repositories whose access is unconfirmed and
    keeps their checkpoints. For example, a GitHub outage pauses collection
    without repeating every export when it ends.

    Returns
    -------
    bool
        False if discovery or a check replaced a damaged cache.
    """
    engine = studio.cache.engine
    linked = await studio.discover_repositories()
    if not studio.cache.is_open_on(engine):
        return False
    if linked.discovery is not Discovery.AUTHORITATIVE:
        LOGGER.warning(f"Roadmap repository discovery {linked.discovery.value}.")
    _retire(collection, linked.has_lost)
    for repository in sorted(linked.accessible):
        try:
            if not await collection.check(repository, clock()):
                LOGGER.warning("Roadmap export unavailable; retrying next pass.")
        except _FAILURES as error:
            _log_unavailable("check", error)
            if is_cache_damage(error):
                await studio.rebuild_cache(engine)
                return False
    return True


def _log_unavailable(step: str, error: Exception) -> None:
    """Record a failed step by its category, for example ``rate_limited``."""
    category = failure_category(error)
    LOGGER.warning(
        f"Roadmap {step} unavailable category={category}; retrying next pass."
    )


def _compose(
    config: StudioServiceConfig, transport: GitHubAppTransport
) -> tuple[RoadmapDiscovery, RoadmapCollection]:
    """Bind the same installation and cache to discovery and publication.

    Returns
    -------
    tuple
        One unopened worker and its collection policy for this workspace.
    """
    studio = StudioService(config)
    documents = compose_roadmaps(config, studio.cache)
    collection = RoadmapCollection(
        RepositoryEvents(transport), functools.partial(documents.collect, transport)
    )
    return studio, collection


@dc.dataclass(frozen=True, slots=True)
class RoadmapAccess:
    """Lend the collector's installation client and the API's directories."""

    transport: GitHubAppTransport
    cache_directory: pathlib.Path
    compose: cabc.Callable[
        [StudioServiceConfig, GitHubAppTransport],
        tuple[RoadmapDiscovery, RoadmapCollection],
    ] = _compose

    def studio_config(self, workspace_id: str, selector: str) -> StudioServiceConfig:
        """Bind discovery to one workspace without creating a second client.

        Returns
        -------
        StudioServiceConfig
            For example, the public ID with the Lody selector ``leynos``.
        """
        return StudioServiceConfig(
            workspace_id=workspace_id,
            workspace_slug=selector,
            cache_directory=self.cache_directory,
            borrowed_transport=self.transport,
        )


async def _run(
    studio: RoadmapDiscovery, collection: RoadmapCollection, schedule: RoadmapSchedule
) -> None:
    """Run immediately and keep the same cursor across observer reconnects."""
    try:
        while True:
            try:
                await collect_pass(studio, collection, schedule.clock)
            except _FAILURES as error:
                _log_unavailable("discovery", error)
            await schedule.sleep(schedule.pause_seconds)
    finally:
        await studio.close()


@contextlib.asynccontextmanager
async def roadmap_worker(
    access: RoadmapAccess,
    store: Store,
    selector: str,
    schedule: RoadmapSchedule = _SCHEDULE,
) -> cabc.AsyncIterator[None]:
    """Own one worker for a workspace, reaping it before GitHub closes.

    Yields
    ------
    None
        The lifetime of the supervisor run, across every source reconnect.
    """
    config = access.studio_config(store.workspace_id, selector)
    studio, collection = access.compose(config, access.transport)
    task = observed_task(_run(studio, collection, schedule), "roadmaps")
    try:
        yield
    finally:
        await cancel_and_reap((task,))
