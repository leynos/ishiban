"""Build persisted catalogue entries from reconciled PR evidence.

For example, the collector supplies a session and its enriched PR facts; this
module classifies the stage and primary target without performing I/O.
"""

import dataclasses
import typing as typ

import msgspec

from ishiban.background_policy import finite_timestamp
from ishiban.collector_defaults import resolved_defaults
from ishiban.default_branch_cache import repository_default
from ishiban.domain import (
    CatalogueEntry,
    PullRequest,
    merge_pull_request_facts,
    retain_pull_request_facts,
)
from ishiban.pr_identity import pr_repository
from ishiban.primary_pr import (
    PersistedCatalogueFacts,
    PrimaryPrTarget,
    classify_primary_pr_coderabbit_review,
    classify_primary_pr_target,
    restore_primary_target,
    retain_primary_pr_target,
    select_primary_pr,
)
from ishiban.workflow import classify

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.domain import PullRequestStackFacts
    from ishiban.inferred_pull_requests import InferredPullRequests
    from ishiban.observation import DiscoveredSession


class CatalogueBuilder:
    """Build entries using one session's classification policy inputs."""

    def __init__(
        self,
        *,
        stack_facts: cabc.Mapping[str, PullRequestStackFacts],
        default_branch_cache: DefaultBranchCache,
        previous_primary_url: str | None = None,
    ) -> None:
        """Bind the policy inputs used for one catalogue entry."""
        self._stack_facts = stack_facts
        self._default_branch_cache = default_branch_cache
        self._previous_primary_url = previous_primary_url

    def build(
        self,
        session: DiscoveredSession,
        prs: list[PullRequest],
        *,
        background_task_sources: list[str] | None = None,
    ) -> CatalogueEntry:
        """Build one persisted catalogue entry from explicit PR evidence.

        Returns
        -------
        CatalogueEntry
            The classified entry with primary-PR target provenance.
        """
        decision = classify(prs)
        primary = select_primary_pr(
            prs,
            self._stack_facts,
            previous_primary_url=self._previous_primary_url,
        )
        primary_target = classify_primary_pr_target(
            prs,
            self._stack_facts,
            repository_default=repository_default(
                self._default_branch_cache,
                primary.url if primary is not None else None,
            ),
            previous_primary_url=self._previous_primary_url,
        )
        has_coderabbit_review = classify_primary_pr_coderabbit_review(
            prs,
            self._stack_facts,
            previous_primary_url=self._previous_primary_url,
        )
        sources = (
            [] if background_task_sources is None else list(background_task_sources)
        )
        return CatalogueEntry(
            session_id=session.id,
            machine_id=session.machine_id,
            title=session.title,
            archived=session.is_archived,
            agent_config_id=session.agent_config_id,
            latest_user_msg_id=session.latest_user_msg_id,
            repo_full_name=session.repo_full_name,
            branch_name=session.branch_name,
            pull_requests=prs,
            stage=decision.stage,
            stage_reason=decision.reason,
            parent_session_id=session.parent_session_id,
            created_at=session.created_at,
            last_message_at=finite_timestamp(session.last_message_at),
            primary_pr_url=primary_target.url,
            primary_pr_base_ref=primary_target.base_ref_name,
            primary_pr_default_branch=primary_target.default_branch_name,
            has_non_default_pr_target=primary_target.targets_non_default_branch,
            has_coderabbit_review=has_coderabbit_review,
            has_background_task=bool(sources),
            background_task_sources=sources,
        )


def resolve_catalogue_entry(
    existing: PersistedCatalogueFacts | None,
    entry: CatalogueEntry,
) -> CatalogueEntry:
    """Apply retention and restoration policy before persistence.

    Callers must serialize catalogue writers within a generation and read
    persisted facts before resolving entries. The collector reads all session
    facts before its single-worker reconciliation loop writes any entry. The
    storage generation fence rejects older writers but does not enforce this
    read-resolve-write ordering within one generation. The write transaction
    re-reads the projection for its shape. This resolver performs no I/O.

    Returns
    -------
    CatalogueEntry
        The entry with retained target and per-PR facts restored.
    """
    target = retain_primary_pr_target(
        None if existing is None else existing.target,
        PrimaryPrTarget(
            url=entry.primary_pr_url,
            base_ref_name=entry.primary_pr_base_ref,
            default_branch_name=entry.primary_pr_default_branch,
            targets_non_default_branch=entry.has_non_default_pr_target,
        ),
        has_pull_requests=bool(entry.pull_requests),
    )
    existing_prs = {} if existing is None else existing.pull_requests
    retained = [
        retain_pull_request_facts(request, existing_prs.get(request.url))
        for request in entry.pull_requests
    ]
    target = restore_primary_target(
        target,
        next(
            (fact for fact in retained if fact.url == target.url),
            None,
        )
        if target.url is not None
        else None,
    )
    return msgspec.structs.replace(
        entry,
        pull_requests=retained,
        primary_pr_url=target.url,
        primary_pr_base_ref=target.base_ref_name,
        primary_pr_default_branch=target.default_branch_name,
        has_non_default_pr_target=target.targets_non_default_branch,
    )


def cached_pull_requests(
    session: DiscoveredSession,
    pr_cache: cabc.Mapping[str, PullRequest],
    default_branch_cache: DefaultBranchCache,
) -> list[PullRequest]:
    """Merge a session's listed PRs with cached GitHub facts.

    A link that is not a GitHub PR URL becomes an explicitly unknown
    association, so a foreign URL never reaches classification.

    Returns
    -------
    list[PullRequest]
        One entry per listed PR, in Lody's order.
    """
    urls = [record.url for record in session.pull_requests]
    defaults = resolved_defaults(default_branch_cache, urls)
    return [
        msgspec.structs.replace(
            merge_pull_request_facts(
                record.url,
                record.status,
                pr_cache.get(record.url),
                defaults[record.url],
            ),
            inferred_from=record.inferred_from,
        )
        if pr_repository(record.url) is not None
        else PullRequest(url="", status="unknown")
        for record in session.pull_requests
    ]


@dataclasses.dataclass(frozen=True, slots=True)
class SessionEvidence:
    """Cached PR evidence shared by one collector's session entries."""

    pr_cache: cabc.Mapping[str, PullRequest]
    stack_facts: cabc.Mapping[str, PullRequestStackFacts]
    default_branch_cache: DefaultBranchCache
    inferred: InferredPullRequests | None = None


def resolve_session_entry(
    session: DiscoveredSession,
    persisted: PersistedCatalogueFacts | None,
    evidence: SessionEvidence,
    *,
    background_task_sources: list[str] | None = None,
) -> CatalogueEntry:
    """Build and resolve one session entry from cached PR evidence.

    Returns
    -------
    CatalogueEntry
        The entry after target and per-PR fact retention.
    """
    if evidence.inferred is not None and persisted is not None:
        session = evidence.inferred.retained(session, persisted.pull_requests.values())
    entry = CatalogueBuilder(
        stack_facts=evidence.stack_facts,
        default_branch_cache=evidence.default_branch_cache,
        previous_primary_url=persisted.primary_url if persisted is not None else None,
    ).build(
        session,
        cached_pull_requests(session, evidence.pr_cache, evidence.default_branch_cache),
        background_task_sources=background_task_sources,
    )
    resolved = resolve_catalogue_entry(persisted, entry)
    if evidence.inferred is not None:
        evidence.inferred.note(resolved)
    return resolved
