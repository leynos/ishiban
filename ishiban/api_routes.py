"""Typed application configuration and process lifetime for the Falcon API.

For example, ``AppConfig(assets=path, github_transport=build)`` passes optional
static assets, workspace identity, cookie signing key and a GitHub App client
factory into :func:`ishiban.api.create_app`.
"""

import contextlib
import dataclasses as dc
import os
import secrets
import typing as typ

from ishiban.studio_service import StudioService, StudioServiceConfig
from ishiban.xdg_paths import select_cache_directory

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from falcon import asgi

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
        Builds a GitHub App client. Pull-request lookups and the Studio each
        call it once, on their first GitHub read, and close their own client.
        Without it, those reads report ``auth``.
    config_directory : pathlib.Path or None, optional
        Directory holding the saved roadmap prompts. Without it, the worker
        looks for the XDG default, and reports the prompts as unavailable when
        there is none.
    cache_directory : pathlib.Path or None, optional
        Disposable XDG cache directory for the remote Studio cache.
    studio_service : StudioService or None, optional
        Optional injected Studio service used by tests or callers.
    """

    assets: pathlib.Path | None = None
    workspace_slug: str | None = None
    cookie_secret: bytes | None = None
    github_transport: cabc.Callable[[], GitHubAppTransport] | None = None
    config_directory: pathlib.Path | None = dc.field(default=None, kw_only=True)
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


class _Closable(typ.Protocol):
    """Own a process, connection or cache until the server exits."""

    async def close(self) -> None:
        """Release the owned resource."""
        ...


class Lifecycle:
    """Keep the database connection lifetime inside Falcon's event loop."""

    def __init__(self, store: Store, readers: cabc.Sequence[_Closable]) -> None:
        """Retain the store and the readers to release before it at shutdown."""
        self.store = store
        self.readers = tuple(readers)

    async def process_startup(
        self, scope: cabc.Mapping[str, object], event: cabc.Mapping[str, object]
    ) -> None:
        """Verify the collector-created schema before serving read-only requests."""
        _ = scope, event
        await self.store.initialize(migrate=False)

    async def process_shutdown(
        self, scope: cabc.Mapping[str, object], event: cabc.Mapping[str, object]
    ) -> None:
        """Release every reader, then the store, even when one fails to close."""
        _ = scope, event
        async with contextlib.AsyncExitStack() as stack:
            stack.push_async_callback(self.store.close)
            for reader in reversed(self.readers):
                stack.push_async_callback(reader.close)

    async def process_response(  # ruff: ignore[no-self-use] - Falcon callback; see developer guide.
        self,
        req: asgi.Request,
        resp: asgi.Response,
        resource: object | None,
        req_succeeded: bool,  # ruff: ignore[boolean-type-hint-positional-argument] - Falcon requires this positional flag.
    ) -> None:
        """Keep local rebuilds and live observations out of heuristic caches.

        For example, reloading after ``bun run build`` fetches the current
        unversioned JavaScript rather than yesterday's interaction handlers.
        """
        _ = req, resource, req_succeeded
        resp.set_header("Cache-Control", "no-store")
