"""Build persisted catalogue entries from reconciled PR evidence.

For example, the collector supplies a session and its enriched PR facts; this
module classifies the stage and primary target without performing I/O.
"""

import typing as typ

from ishiban.collector_defaults import repository_default
from ishiban.domain import CatalogueEntry, PullRequest
from ishiban.primary_pr import classify_primary_pr_target, select_primary_pr
from ishiban.workflow import classify

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.domain import PullRequestStackFacts
    from ishiban.protocol import RawSession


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

    def build(self, session: RawSession, prs: list[PullRequest]) -> CatalogueEntry:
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
        return CatalogueEntry(
            session_id=session.id,
            machine_id=session.machine_id,
            title=session.title,
            archived=session.is_archived,
            repo_full_name=session.repo_full_name,
            branch_name=session.branch_name,
            pull_requests=prs,
            stage=decision.stage,
            stage_reason=decision.reason,
            parent_session_id=session.parent_session_id,
            created_at=session.created_at,
            primary_pr_url=primary_target.url,
            primary_pr_base_ref=primary_target.base_ref_name,
            primary_pr_default_branch=primary_target.default_branch_name,
            has_non_default_pr_target=primary_target.targets_non_default_branch,
        )
