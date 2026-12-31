"""Bounded GitHub enrichment caches owned by one collector refresh cycle."""

import collections.abc as cabc
import typing as typ

import msgspec

from ishiban.collector_catalogue import SessionEvidence
from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.collector_health import ENRICHMENT_WARNING
from ishiban.github_translation import to_domain_stack_facts
from ishiban.inferred_pull_requests import InferredPullRequests
from ishiban.pr_identity import PR_URL, pr_repository
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.domain import PullRequest, PullRequestStackFacts
    from ishiban.github_pr import PullRequestLookupResult
    from ishiban.observation import CataloguePage, PullRequestSummary
    from ishiban.primary_pr import PersistedCatalogueFacts


class CatalogueFactsStore(typ.Protocol):
    """Expose persisted catalogue facts in domain form."""

    async def catalogue_facts(self, session_id: str) -> PersistedCatalogueFacts | None:
        """Return persisted catalogue facts for one session."""
        ...


async def read_catalogue_facts(
    store: CatalogueFactsStore,
    catalogue: CataloguePage,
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

    def __init__(self, inferred: InferredPullRequests | None = None) -> None:
        """Start with empty caches and no enrichment warning."""
        self.inferred = inferred or InferredPullRequests()
        self.pr_cache: dict[str, PullRequest] = {}
        self.pr_stack_cache: dict[str, PullRequestStackFacts] = {}
        self.enrichment_error: str | None = None
        self.defaults_status = SharedDefaultsStatus.OK

    def evidence(self, default_branches: DefaultBranchCache) -> SessionEvidence:
        """Present the current facts for building catalogue entries.

        Returns
        -------
        SessionEvidence
            A view of these caches, not a copy.
        """
        return SessionEvidence(
            self.pr_cache, self.pr_stack_cache, default_branches, self.inferred
        )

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

    def needs_enrichment(
        self, pr: PullRequestSummary, default_branches: DefaultBranchCache
    ) -> bool:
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
        if lookup.is_partial:
            self._clear_unverified_reviews(lookup.records)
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

    def _clear_unverified_reviews(
        self, records: cabc.Mapping[str, PullRequest]
    ) -> None:
        """Drop review cues absent from a partial refresh of the current head."""
        for url, cached in self.pr_cache.items():
            if url in records or not cached.has_coderabbit_review:
                continue
            # A missed refresh cannot verify a review against the current head.
            self.pr_cache[url] = msgspec.structs.replace(
                cached, has_coderabbit_review=False
            )


async def enrich_pull_requests(
    catalogue: CataloguePage,
    *,
    caches: EnrichmentCaches,
    default_branches: DefaultBranchCache,
    lookup: cabc.Callable[[list[str]], cabc.Awaitable[PullRequestLookupResult]],
) -> None:
    """Refresh active and stale PR facts with bounded GitHub queries."""
    urls = sorted({
        pr.url
        for session in catalogue.sessions
        for pr in session.pull_requests
        if PR_URL.fullmatch(pr.url) and caches.needs_enrichment(pr, default_branches)
    })
    caches.remember(await lookup(urls), default_branches)
