"""Build the collector's GitHub client and explain missing settings.

``ishiban collect`` needs GitHub unless ``--no-github`` is given, so a bad
setting stops the command with a remedy instead of a later lookup failure.
"""

import pathlib
import typing as typ

import cyclopts

from ishiban.github_app_config import (
    CONFIG_FILENAME,
    DEFAULT_PEM_FILENAME,
    GitHubAppAuthError,
)
from ishiban.github_branch_prs import BranchPullRequests
from ishiban.github_transport import build_github_app_transport
from ishiban.inferred_pull_requests import InferredPullRequests
from ishiban.worktree_upstreams import WorktreeUpstreams, lody_data_directory

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_transport import GitHubAppTransport


def build_collector_github_transport(
    config_directory: pathlib.Path, *, environ: cabc.Mapping[str, str]
) -> GitHubAppTransport:
    """Build the collector's GitHub client, or explain how to configure it.

    ``environ`` supplies the ``ISHIBAN_GITHUB_APP_*`` overrides.

    Returns
    -------
    GitHubAppTransport
        Client that the command closes.

    Raises
    ------
    cyclopts.ValidationError
        If the settings or the owner-only private key are missing or invalid.
    """
    try:
        return build_github_app_transport(config_directory, environ=environ)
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


def build_inference(
    client: GitHubAppTransport | None, *, environ: cabc.Mapping[str, str]
) -> InferredPullRequests:
    """Bind upstream evidence on this machine to the collector's GitHub client.

    Returns
    -------
    InferredPullRequests
        Without a client it infers nothing new and keeps stored inferences.
    """
    if client is None:
        return InferredPullRequests()
    root = lody_data_directory(environ, pathlib.Path.home())
    return InferredPullRequests((WorktreeUpstreams(root), BranchPullRequests(client)))
