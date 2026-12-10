"""Bounded GitHub enrichment caches owned by one collector refresh cycle."""

import collections.abc as cabc
import typing as typ

from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.github_translation import to_domain_stack_facts
from ishiban.pr_identity import pr_repository
from ishiban.primary_pr import retained_primary_candidate

if typ.TYPE_CHECKING:
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.domain import PullRequest, PullRequestStackFacts
    from ishiban.github_pr import PullRequestLookupResult
    from ishiban.protocol import Catalogue, RawPR

ENRICHMENT_WARNING = "GitHub title enrichment unavailable; cached facts may be stale."


class SessionProjectionStore(typ.Protocol):
    """Expose the persisted session projection used for retention."""

    async def session_projection(self, session_id: str) -> dict[str, object] | None:
        """Return the current projection for one session."""
        ...


async def read_session_projections(
    store: SessionProjectionStore,
    catalogue: Catalogue,
) -> dict[str, dict[str, object] | None]:
    """Read each session's persisted projection once per reconciliation.

    Returns
    -------
    dict of str to dict or None
        Current projection by session identity.
    """
    return {
        session.id: await store.session_projection(session.id)
        for session in catalogue.sessions
    }


def retained_primary_urls(
    catalogue: Catalogue,
    projections: cabc.Mapping[str, dict[str, object] | None],
    stack_facts: cabc.Mapping[str, PullRequestStackFacts],
) -> dict[str, str]:
    """Return persisted primaries for sessions lacking their own stack evidence.

    Returns
    -------
    dict of str to str
        Persisted primary PR URL by session identity.
    """
    primary_urls: dict[str, str] = {}
    for session in catalogue.sessions:
        projection = projections.get(session.id)
        persisted = None if projection is None else projection.get("primaryPrUrl")
        if not isinstance(persisted, str):
            continue
        retained = retained_primary_candidate(
            pr_urls=(record.url for record in session.pull_requests),
            stack_facts=stack_facts,
            persisted_primary_url=persisted,
        )
        if retained is not None:
            primary_urls[session.id] = retained
    return primary_urls


class EnrichmentCaches:
    """Own one collector's bounded PR and stack enrichment caches."""

    def __init__(self) -> None:
        """Start with empty caches and no enrichment warning."""
        self.pr_cache: dict[str, PullRequest] = {}
        self.pr_stack_cache: dict[str, PullRequestStackFacts] = {}
        self.enrichment_error: str | None = None
        self.defaults_status = SharedDefaultsStatus.OK

    def needs_enrichment(self, pr: RawPR, default_branches: DefaultBranchCache) -> bool:
        """Report whether one PR needs refreshed GitHub facts.

        Returns
        -------
        bool
            ``True`` for active or uncached PRs, and for cached terminal PRs
            whose repository default has expired.
        """
        if pr.status in {"draft", "open"} or pr.url not in self.pr_cache:
            return True
        repository = pr_repository(pr.url)
        return repository is not None and default_branches.get(repository) is None

    def remember(
        self, lookup: PullRequestLookupResult, default_branches: DefaultBranchCache
    ) -> None:
        """Retain successful facts and apply discovered default branches."""
        self.pr_cache.update(lookup.records)
        if isinstance(lookup.stack, cabc.Mapping):
            self.pr_stack_cache.update({
                url: to_domain_stack_facts(url, facts)
                for url, facts in lookup.stack.items()
            })
        if isinstance(lookup.default_branches, cabc.Mapping):
            for repository, branch in lookup.default_branches.items():
                default_branches.remember(repository, branch)
        self.enrichment_error = ENRICHMENT_WARNING if lookup.is_partial else None
