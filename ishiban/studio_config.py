"""Construction dependencies shared by the Studio resources.

``api_routes`` builds one ``StudioServiceConfig`` and ``studio_service`` reads
it. The defaults name the production adapters, so a test replaces only the
GitHub, Lody, clock or exporter dependency that it scripts.
``compose_roadmaps`` binds the roadmap reader's adapters for the service and the
collector.
"""

import dataclasses as dc
import functools
import typing as typ

from ishiban.github_pr import unconfigured_transport
from ishiban.roadmap_exporter import MapspliceExporter
from ishiban.roadmap_resolution import ResolutionPorts, RoadmapRevision
from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_roadmap import CachedRoadmaps, RoadmapRefresher, list_documents
from ishiban.studio_roadmap_reads import GitHubRoadmaps

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_exporter import RoadmapExporter
    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.storage.remote_cache_privacy import RoadmapCopy
    from ishiban.studio_lody import StudioLodyReader


@dc.dataclass(frozen=True, slots=True)
class StudioServiceConfig:
    """Configuration dependencies for one :class:`StudioService` instance.

    ``transport_factory`` builds the GitHub App client for the first GitHub
    read. Without it, those reads report ``auth``.
    """

    workspace_id: str
    workspace_slug: str
    cache_directory: pathlib.Path
    transport_factory: cabc.Callable[[], GitHubAppTransport] | None = None
    lody_reader: StudioLodyReader | None = None
    clock: CacheClock = dc.field(default_factory=CacheClock)
    exporter: RoadmapExporter = dc.field(default_factory=MapspliceExporter)
    # The lender closes this client; see ``studio_github_binding``.
    borrowed_transport: GitHubAppTransport | None = None

    def build_transport(self) -> GitHubAppTransport:
        """Build the GitHub App client on first use, e.g. a repository read.

        Returns
        -------
        GitHubAppTransport
            A client that the caller must close.
        """
        return (self.transport_factory or unconfigured_transport)()


def compose_roadmaps(
    config: StudioServiceConfig,
    store: RemoteCacheStore,
    *,
    clock: cabc.Callable[[], str] | None = None,
) -> RoadmapRefresher:
    """Bind one worker's roadmap reader to GitHub, SQLite and the exporter.

    ``config`` supplies the workspace and the exporter. ``clock`` returns the
    ISO 8601 UTC time at which each check starts, and defaults to the cache's
    own clock. For example,
    ``compose_roadmaps(config, store).cached.recent("a/b")`` reads only the
    shared cache.

    Returns
    -------
    RoadmapRefresher
        The commands, whose ``cached`` attribute is the cache-only query.
    """
    now = clock or store.clock.now_iso
    exporter = config.exporter

    def publications(revision: RoadmapRevision) -> SharedPublications:
        """Bind the shared rows of one revision to a check starting now.

        Returns
        -------
        SharedPublications
            Storage that cannot overwrite the result of a later check.
        """
        return SharedPublications(store, now(), revision)

    def ports(
        transport: GitHubAppTransport, revision: RoadmapRevision, pending: RoadmapCopy
    ) -> ResolutionPorts:
        """Bind the resolution policy to this worker's adapters.

        Returns
        -------
        ResolutionPorts
            GitHub, SQLite and exporter operations for one read.
        """
        github = GitHubRoadmaps(transport, store)
        return ResolutionPorts(
            ref=functools.partial(github.ref, revision),
            text=github.text,
            identify=exporter.identity,
            render=functools.partial(
                exporter.export, directory=store.cache_directory / "tmp"
            ),
            publications=SharedPublications(store, now(), revision, pending),
            discover=functools.partial(
                list_documents, github.documents, deadline_seconds=5.0
            )
            if revision is RoadmapRevision.HEAD
            else None,
        )

    cached = CachedRoadmaps(
        config.workspace_id,
        exporter.identity,
        store.roadmap_access.begin_roadmap_read,
        publications,
    )
    return RoadmapRefresher(cached, ports)
