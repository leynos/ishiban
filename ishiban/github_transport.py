"""Compose a GitHub App client from configuration, and re-export wire models.

For example, ``build_github_app_transport(directory)`` reads the settings and
private key once and returns a client that the caller must close. Pass its
``read_pr_batch`` to ``ishiban.github_pr.read_pull_requests``, which never reads
configuration itself.
"""

import os
import typing as typ

from ishiban.github_app_config import (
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
from ishiban.xdg_paths import resolve_config_path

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
        resolved_dir = resolve_config_path(config_directory, environ=env)
    except ValueError as error:
        message = "GitHub App configuration directory could not be resolved."
        raise GitHubAppAuthError(message) from error
    config = load_github_app_config(resolved_dir, environ=env)
    if config is None:
        message = "GitHub App is not configured."
        raise GitHubAppAuthError(message)
    private_key = load_private_key(config, config_directory=resolved_dir, environ=env)
    return GitHubAppTransport(config, private_key, http_transport=http_transport)
