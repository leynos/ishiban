"""Bounded GitHub enrichment caches owned by one collector refresh cycle."""

import collections.abc as cabc
import typing as typ

from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.github_translation import to_domain_stack_facts
from ishiban.pr_identity import pr_repository

if typ.TYPE_CHECKING:
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.domain import PullRequest, PullRequestStackFacts
    from ishiban.github_pr import PullRequestLookupResult
    from ishiban.protocol import RawPR

ENRICHMENT_WARNING = "GitHub title enrichment unavailable; cached facts may be stale."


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
