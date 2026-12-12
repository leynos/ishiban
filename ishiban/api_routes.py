"""Typed application configuration and cookie-secret fallback for the Falcon API.

For example, ``AppConfig(assets=path, github_transport=build)`` passes optional
static assets, workspace identity, cookie signing key and a GitHub App client
factory into :func:`ishiban.api.create_app`.
"""

import dataclasses as dc
import os
import secrets
import typing as typ

from ishiban.studio_service import StudioService, StudioServiceConfig
from ishiban.xdg_paths import select_cache_directory

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class AppConfig:
    """Optional assets, workspace identity, cookies, cache and GitHub access.

    Parameters
    ----------
    assets : pathlib.Path or None, optional
        Static browser build directory mounted at ``/`` when present.
    workspace_slug : str or None, optional
        Configured workspace selector overriding the store ID in views.
    cookie_secret : bytes or None, optional
        Symmetric signing secret for interface-state cookies.
    github_transport : Callable or None, optional
        Builds the GitHub App client for the first pull-request lookup.
        Without it, those lookups report ``auth``.
    cache_directory : pathlib.Path or None, optional
        Disposable XDG cache directory for the remote Studio cache.
    studio_service : StudioService or None, optional
        Optional injected Studio service used by tests or callers.
    """

    assets: pathlib.Path | None = None
    workspace_slug: str | None = None
    cookie_secret: bytes | None = None
    github_transport: cabc.Callable[[], GitHubAppTransport] | None = None
    cache_directory: pathlib.Path | None = None
    studio_service: StudioService | None = None


def build_default_studio_service(store: Store, cfg: AppConfig) -> StudioService:
    """Create the default read-only :class:`StudioService` for ``create_app``.

    Returns
    -------
    StudioService
        Configured Studio service backed by the selected cache directory.
    """
    cache_dir = cfg.cache_directory or select_cache_directory(
        None, environ=os.environ, command_chain=("serve",)
    )
    return StudioService(
        StudioServiceConfig(
            workspace_id=store.workspace_id,
            workspace_slug=cfg.workspace_slug or store.workspace_id,
            cache_directory=cache_dir,
            transport_factory=cfg.github_transport,
        )
    )


def resolve_app_config(
    settings: pathlib.Path | AppConfig | None, *, cookie_secret: bytes | None
) -> AppConfig:
    """Normalize ``create_app`` settings, filling only an omitted secret.

    For example, ``resolve_app_config(Path("dist"), cookie_secret=key)`` mounts
    ``dist`` and signs with ``key``.

    Returns
    -------
    AppConfig
        Settings whose own ``cookie_secret`` wins over the argument.
    """
    cfg = settings if isinstance(settings, AppConfig) else AppConfig(assets=settings)
    if cfg.cookie_secret is None:
        return dc.replace(cfg, cookie_secret=cookie_secret)
    return cfg


def default_cookie_secret(cfg: AppConfig) -> bytes:
    """Return the configured cookie secret or generate a fresh 32-byte key.

    Parameters
    ----------
    cfg : AppConfig
        Application configuration that may supply ``cookie_secret``.

    Returns
    -------
    bytes
        Symmetric signing secret for :class:`InterfaceStateCookies`.
    """
    return cfg.cookie_secret or secrets.token_bytes(32)
