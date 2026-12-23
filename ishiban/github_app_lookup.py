"""Read pull-request facts through one GitHub App client that the caller closes.

For example, ``AppPullRequestLookup(build)`` calls ``build()`` for its first
lookup, reuses that client for later ones, and releases it in ``close()``.
Composition roots create it and pass it to ``PullRequestTitles`` as ``lookup``,
so the title reader owns neither a client nor its settings.
"""

import time
import typing as typ

from ishiban.github_pr import read_pull_requests, unconfigured_transport

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.github_app_http import GitHubResult
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.github_pr import PullRequestLookupResult

# One second below ``PullRequestTitles``' own limit. The client stops first and
# returns the installations that finished, instead of losing them to a cancel.
LOOKUP_BUDGET_SECONDS = 19.0


class AppPullRequestLookup:
    """Own one lazily built GitHub App client and bound each lookup through it."""

    def __init__(
        self,
        transport_factory: cabc.Callable[[], GitHubAppTransport] | None = None,
        *,
        clock: cabc.Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep the factory until a lookup needs it.

        For example, a missing key does not stop the board from starting. An
        omitted factory reports ``auth`` for every lookup.
        """
        self._transport_factory = transport_factory or unconfigured_transport
        self._clock = clock
        self._transport: GitHubAppTransport | None = None

    async def __call__(
        self,
        urls: list[str],
        *,
        default_branches: DefaultBranchCache | None = None,
    ) -> PullRequestLookupResult:
        """Read ``urls`` in batches that share one budget.

        Returns
        -------
        PullRequestLookupResult
            Available facts, marked partial when a batch ran out of time.
        """
        if self._transport is None:
            self._transport = self._transport_factory()
        transport = self._transport
        deadline = self._clock() + LOOKUP_BUDGET_SECONDS

        def read_batch(
            batch_urls: list[str],
            *,
            known_defaults: cabc.Mapping[str, str] | None = None,
        ) -> cabc.Awaitable[tuple[GitHubResult, int]]:
            return transport.read_pr_batch(
                batch_urls,
                known_defaults=known_defaults,
                budget_seconds=deadline - self._clock(),
            )

        return await read_pull_requests(
            urls, default_branches=default_branches, transport=read_batch
        )

    async def close(self) -> None:
        """Close the client if a lookup built one; later calls do nothing."""
        transport, self._transport = self._transport, None
        if transport is not None:
            await transport.close()
