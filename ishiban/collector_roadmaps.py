"""Drive one read-only roadmap worker for the lifetime of a collector.

The worker shares the Studio cache directory with the API. Its event cursor
is private to this process, so a restart always rechecks the current head.
"""

import asyncio
import contextlib
import dataclasses as dc
import functools
import http
import time
import typing as typ

import msgspec
from sqlalchemy.exc import SQLAlchemyError

from ishiban import diagnostics
from ishiban.github_app_config import GitHubAppError
from ishiban.protocol import ProtocolError
from ishiban.roadmap_collection import Changes, RoadmapCollection
from ishiban.studio_github import parse_repo_slug
from ishiban.studio_roadmap import Roadmaps
from ishiban.studio_service import StudioService
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.studio_config import StudioServiceConfig

LOGGER = diagnostics.get_logger("ishiban.collector_roadmaps")
_FAILURES = (GitHubAppError, ValueError, OSError, SQLAlchemyError, msgspec.DecodeError)
_POLL_SECONDS = 300


class _Repository(msgspec.Struct):
    """Repository identity returned by the GitHub events endpoint."""

    name: str


class _Event(msgspec.Struct):
    """Ignore event payloads, which are neither evidence nor trusted refs."""

    id: str
    type: str
    repo: _Repository


@dc.dataclass(frozen=True, slots=True)
class RepositoryEvents:
    """Read the newest repository events with the configured installation."""

    transport: GitHubAppTransport

    async def changes(self, repository: str, validator: str | None) -> Changes | None:
        """Read one bounded page, rejecting events from other repositories.

        Returns
        -------
        Changes or None
            Push identifiers and a validator, or None for an unchanged page.

        Raises
        ------
        ProtocolError
            If the status or repository identity contradicts the request.
        """
        owner, name = parse_repo_slug(repository)
        response = await self.transport.get_rest(
            owner, f"/repos/{owner}/{name}/events", etag=validator
        )
        if response.status_code == http.HTTPStatus.NOT_MODIFIED:
            return None
        if response.status_code != http.HTTPStatus.OK:
            message = "Unexpected repository event response."
            raise ProtocolError(message)
        events = msgspec.json.decode(response.body, type=list[_Event])
        if any(
            event.repo.name.lower() != repository or not event.id for event in events
        ):
            message = "Invalid repository event identity."
            raise ProtocolError(message)
        return Changes(
            response.etag, tuple(e.id for e in events if e.type == "PushEvent")
        )


async def _repositories(studio: StudioService) -> set[str]:
    """Discover links through the same installation sync used by Studio.

    Returns
    -------
    set[str]
        Validated, accessible repositories in the configured workspace.
    """
    result = await studio.get_repositories()
    rows = result.payload.get("repositories")
    if result.status_code != http.HTTPStatus.OK or not isinstance(rows, list):
        LOGGER.warning("Roadmap repository discovery unavailable.")
        return set()
    repositories: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("accessStatus") != "accessible":
            continue
        slug = row.get("repository")
        if isinstance(slug, str):
            with contextlib.suppress(ProtocolError):
                repositories.add("/".join(parse_repo_slug(slug)))
    return repositories


async def collect_pass(studio: StudioService, collection: RoadmapCollection) -> None:
    """Check linked repositories serially so exports cannot exhaust the host."""
    repositories = await _repositories(studio)
    collection.retain(repositories)
    for repository in sorted(repositories):
        try:
            if not await collection.check(repository, time.monotonic()):
                LOGGER.warning("Roadmap export unavailable; retrying next pass.")
        except _FAILURES:
            LOGGER.warning("Roadmap check unavailable; retrying next pass.")


async def _run(config: StudioServiceConfig, transport: GitHubAppTransport) -> None:
    """Run immediately and keep the same cursor across observer reconnects."""
    studio = StudioService(config)
    try:
        documents = Roadmaps(config.workspace_id, studio.cache, config.exporter)
        collection = RoadmapCollection(
            RepositoryEvents(transport), functools.partial(documents.collect, transport)
        )
        while True:
            try:
                await collect_pass(studio, collection)
            except _FAILURES:
                LOGGER.warning("Roadmap discovery unavailable; retrying next pass.")
            await asyncio.sleep(_POLL_SECONDS)
    finally:
        await studio.close()


@contextlib.asynccontextmanager
async def roadmap_worker(
    config: StudioServiceConfig, transport: GitHubAppTransport | None
) -> cabc.AsyncIterator[None]:
    """Own one optional worker, reaping it before the collector closes GitHub.

    Yields
    ------
    None
        The lifetime of Lody observation, including polling and backoff.
    """
    if transport is None:
        yield
        return
    task = asyncio.create_task(_run(config, transport))
    try:
        yield
    finally:
        await cancel_and_reap((task,))
