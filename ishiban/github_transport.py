"""Bounded GitHub App GraphQL transport and wire response models for PR reads.

For example, ``read_github_result(urls, known_defaults=defaults)`` queries
GitHub GraphQL via the configured ``ishiban-observatory`` GitHub App
installation transport without invoking ``gh`` or personal user tokens.
"""

import os
import typing as typ

import cyclopts

from ishiban.github_app_config import (
    CONFIG_FILENAME,
    DEFAULT_PEM_FILENAME,
    GitHubAppAuthError,
    load_github_app_config,
    load_private_key,
)
from ishiban.github_app_http import (
    MAX_GITHUB_BYTES,
    GitHubDefaultBranchRef,
    GitHubError,
    GitHubPR,
    GitHubRepository,
    GitHubResult,
)
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.xdg_paths import select_config_directory

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    import httpx2

__all__ = [
    "MAX_GITHUB_BYTES",
    "GitHubDefaultBranchRef",
    "GitHubError",
    "GitHubPR",
    "GitHubRepository",
    "GitHubResult",
    "build_github_app_transport",
    "read_github_result",
]


def build_github_app_transport(
    config_directory: pathlib.Path | None = None,
    *,
    environ: cabc.Mapping[str, str] | None = None,
    http_transport: httpx2.AsyncBaseTransport | None = None,
) -> GitHubAppTransport:
    """Build a configured :class:`GitHubAppTransport` from XDG config and env.

    Returns
    -------
    GitHubAppTransport
        Bounded async HTTPS client authenticated as the configured GitHub App.

    Raises
    ------
    GitHubAppAuthError
        If the configuration directory cannot be resolved, ``[github_app]`` is
        unconfigured, or the PEM private key fails validation.

    Examples
    --------
    Callers own closing the returned transport via ``await transport.close()``.
    """
    env = os.environ if environ is None else environ
    try:
        resolved_dir = select_config_directory(
            config_directory, environ=env, command_chain=("github",)
        )
    except cyclopts.ValidationError as error:
        message = "GitHub App configuration directory could not be resolved."
        raise GitHubAppAuthError(message) from error
    config = load_github_app_config(resolved_dir, environ=env)
    if config is None:
        message = "GitHub App is not configured."
        raise GitHubAppAuthError(message)
    private_key = load_private_key(config, config_directory=resolved_dir, environ=env)
    return GitHubAppTransport(config, private_key, http_transport=http_transport)


async def read_github_result(
    urls: list[str],
    *,
    known_defaults: cabc.Mapping[str, str] | None = None,
    config_directory: pathlib.Path | None = None,
    environ: cabc.Mapping[str, str] | None = None,
) -> tuple[GitHubResult, int]:
    """Query one bounded PR batch via the configured GitHub App transport.

    Opens one bounded :class:`GitHubAppTransport` for standalone callers and
    closes its connection pool before returning. Long-lived ``collect`` and
    ``serve`` processes inject a shared :class:`GitHubAppTransport` so
    installation tokens stay cached in memory across batches.

    Returns
    -------
    tuple[GitHubResult, int]
        Decoded GraphQL data and ``0`` when complete or ``1`` when partial.
    """
    transport = build_github_app_transport(config_directory, environ=environ)
    try:
        return await transport.read_pr_batch(urls, known_defaults=known_defaults)
    finally:
        await transport.close()


def require_collector_github_transport(
    config_directory: pathlib.Path,
) -> GitHubAppTransport:
    """Validate GitHub App settings at ``collect`` startup or fail fast.

    Returns
    -------
    GitHubAppTransport
        Configured transport ready for collector PR batch lookups.

    Raises
    ------
    cyclopts.ValidationError
        If ``config.toml``, ``ISHIBAN_GITHUB_APP_ID``, or the ``0600`` PEM key
        is missing or invalid.
    """
    try:
        return build_github_app_transport(config_directory, environ=os.environ)
    except GitHubAppAuthError as error:
        config_path = config_directory / CONFIG_FILENAME
        pem_path = config_directory / DEFAULT_PEM_FILENAME
        message = (
            f"{error} Configure [github_app] with app_id in {config_path} and "
            f"an owner-only private key at {pem_path} "
            f"(for example 'chmod 600 {pem_path}'), or pass --no-github to "
            "disable GitHub lookups."
        )
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=("collect",)
        ) from error
