"""Construction dependencies shared by the Studio resources."""

import dataclasses as dc
import os
import typing as typ

from ishiban.github_transport import build_github_app_transport
from ishiban.xdg_paths import select_config_directory

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.studio_lody import StudioLodyReader


@dc.dataclass(frozen=True, slots=True)
class StudioServiceConfig:
    """Configuration dependencies for one :class:`StudioService` instance."""

    workspace_id: str
    workspace_slug: str
    cache_directory: pathlib.Path
    config_directory: pathlib.Path | None = None
    transport_factory: cabc.Callable[[], GitHubAppTransport] | None = None
    lody_reader: StudioLodyReader | None = None

    def build_transport(self) -> GitHubAppTransport:
        """Construct the configured transport on first use, e.g. a repository read.

        Returns
        -------
        GitHubAppTransport
            Injected transport or the configured GitHub App client.
        """
        if self.transport_factory is not None:
            return self.transport_factory()
        directory = self.config_directory or select_config_directory(
            None, environ=os.environ, command_chain=("serve",)
        )
        return build_github_app_transport(directory, environ=os.environ)
