"""Bounded GitHub enrichment caches owned by one collector refresh cycle."""

import collections.abc as cabc
import typing as typ

from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.github_translation import to_domain_stack_facts
from ishiban.pr_identity import pr_repository
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.domain import PullRequest, PullRequestStackFacts
    from ishiban.github_pr import PullRequestLookupResult
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.protocol import Catalogue, RawPR

ENRICHMENT_WARNING = "GitHub title enrichment unavailable; cached facts may be stale."


class CatalogueFactsStore(typ.Protocol):
    """Expose persisted catalogue facts in domain form."""

    async def catalogue_facts(self, session_id: str) -> PersistedCatalogueFacts | None:
        """Return persisted catalogue facts for one session."""
        ...


async def read_catalogue_facts(
    store: CatalogueFactsStore,
    catalogue: Catalogue,
) -> dict[str, PersistedCatalogueFacts | None]:
    """Read each session's persisted catalogue facts once per reconciliation.

    Returns
    -------
    dict of str to PersistedCatalogueFacts or None
        Persisted facts by session identity.
    """
    return {
        session.id: await storage_call(store.catalogue_facts(session.id))
        for session in catalogue.sessions
    }


class EnrichmentCaches:
    """Own one collector's bounded PR and stack enrichment caches."""

    def __init__(self) -> None:
        """Start with empty caches and no enrichment warning."""
        self.pr_cache: dict[str, PullRequest] = {}
        self.pr_stack_cache: dict[str, PullRequestStackFacts] = {}
        self.enrichment_error: str | None = None
        self.defaults_status = SharedDefaultsStatus.OK

    def retain(self, urls: cabc.Iterable[str]) -> None:
        """Drop facts for PRs outside the current catalogue.

        Both caches are bounded by the workspace's current associations rather
        than growing for the collector's lifetime.
        """
        current = set(urls)
        for url in [url for url in self.pr_cache if url not in current]:
            del self.pr_cache[url]
        for url in [url for url in self.pr_stack_cache if url not in current]:
            del self.pr_stack_cache[url]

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


class EnrichmentView:
    """Expose one collector's bounded enrichment state without copying it."""

    enrichment: EnrichmentCaches

    @property
    def pr_cache(self) -> dict[str, PullRequest]:
        """The bounded process-local GitHub PR facts."""
        return self.enrichment.pr_cache

    @property
    def pr_stack_cache(self) -> dict[str, PullRequestStackFacts]:
        """The bounded process-local GitHub stack facts."""
        return self.enrichment.pr_stack_cache

    @property
    def enrichment_error(self) -> str | None:
        """The current bounded enrichment warning, if any."""
        return self.enrichment.enrichment_error

    @property
    def defaults_status(self) -> SharedDefaultsStatus:
        """The last shared default-branch synchronization outcome."""
        return self.enrichment.defaults_status
