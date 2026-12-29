"""Own the loopback GitHub App scenario shared by Studio and PR behaviour tests."""

import contextlib
import pathlib
import typing as typ

import test_github_pr_support as fixtures
from simulacat.orchestration import start_sim_script, stop_sim_process
from studio_support import linked_reader, studio_issue

from ishiban.github_app_config import GitHubAppConfig
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@contextlib.contextmanager
def simulated_app(
    directory: pathlib.Path,
    owners: dict[str, int],
    *,
    rate_limit_after_requests: int | None = None,
) -> cabc.Iterator[str]:
    """Run a seeded GitHub App, for example with one installation per owner.

    Yields
    ------
    str
        An isolated API endpoint valid until the caller leaves the context.
    """
    seed = {
        "installations": [
            fixtures.make_installation_payload(number, login)
            for login, number in owners.items()
        ],
        "issue": studio_issue(),
        "expires": fixtures.future_expires_iso(),
        "rateLimitAfterRequests": rate_limit_after_requests,
    }
    script = pathlib.Path(__file__).with_name("github-app-scenario.ts")
    process, port = start_sim_script(seed, directory, script)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        stop_sim_process(process)


def simulated_transport(endpoint: str) -> GitHubAppTransport:
    """Create a client bound to a running scenario.

    Returns
    -------
    GitHubAppTransport
        A client with the same installation discovery as the live service.
    """
    return GitHubAppTransport(
        GitHubAppConfig(app_id=6169224, api_base_url=endpoint), fixtures.TEST_RSA_KEY
    )


def simulated_studio_service(
    cache: pathlib.Path, workspace: str, endpoint: str
) -> StudioService:
    """Bind the issue scenario to the same simulated App for warm and cold reads.

    Returns
    -------
    StudioService
        Worker that the scenario or the ASGI application closes.
    """
    return StudioService(
        StudioServiceConfig(
            workspace_id=workspace,
            workspace_slug="leynos",
            cache_directory=cache,
            transport_factory=lambda: simulated_transport(endpoint),
            lody_reader=linked_reader("leynos/ishiban"),
        )
    )
