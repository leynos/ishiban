"""Construction dependencies shared by the Studio resources."""

import dataclasses as dc
import typing as typ

from ishiban.github_pr import unconfigured_transport
from ishiban.storage.remote_cache_clock import CacheClock

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.roadmap_exporter import MapspliceExporter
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
    exporter: MapspliceExporter | None = None

    def build_transport(self) -> GitHubAppTransport:
        """Build the GitHub App client on first use, e.g. a repository read.

        Returns
        -------
        GitHubAppTransport
            A client that the caller must close.
        """
        return (self.transport_factory or unconfigured_transport)()
