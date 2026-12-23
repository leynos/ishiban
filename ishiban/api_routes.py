"""Typed application configuration and cookie-secret fallback for the Falcon API.

For example, ``AppConfig(assets=path, github_transport=build)`` passes optional
static assets, workspace identity, cookie signing key and a GitHub App client
factory into :func:`ishiban.api.create_app`.
"""

import dataclasses as dc
import secrets
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport


@dc.dataclass(frozen=True, slots=True)
class AppConfig:
    """Optional assets, workspace identity, cookies and GitHub access.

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
    """

    assets: pathlib.Path | None = None
    workspace_slug: str | None = None
    cookie_secret: bytes | None = None
    github_transport: cabc.Callable[[], GitHubAppTransport] | None = None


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
