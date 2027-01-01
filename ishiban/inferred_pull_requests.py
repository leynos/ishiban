"""Associate sessions with their upstream branch's pull request.

The collector asks this service before each catalogue publication. It fills in
sessions for which Lody lists no pull request, and leaves every other session
alone. Later enrichment, primary selection and workflow rules then treat the
inferred link as they treat an explicit one.
"""

import asyncio
import dataclasses as dc
import itertools
import time
import typing as typ

from ishiban import diagnostics
from ishiban.github_app_config import GitHubAppError, GitHubRateLimitError
from ishiban.github_app_diagnostics import failure_category
from ishiban.github_branch_prs import BRANCHES_PER_QUERY, Answers
from ishiban.observation import PullRequestSummary
from ishiban.pr_inference import Inference, Upstream
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.domain import CatalogueEntry, PullRequest
    from ishiban.observation import CataloguePage, DiscoveredSession
    from ishiban.pr_inference import BranchPullRequest

LOGGER = diagnostics.get_logger(__name__)
# A found or absent pull request is asked about again after this long.
ANSWER_SECONDS = 900.0
# Archived work rarely gains a pull request.
ARCHIVED_ANSWER_SECONDS = 86_400.0
RATE_LIMIT_SECONDS = 3600.0
# A fast local clock can make GitHub's reset time look past.
MIN_PAUSE_SECONDS = 60.0
MAX_WORKTREES = 40
# Slow disks must not use up the collector's two-minute refresh.
WORKTREES_SECONDS = 30.0
MAX_QUERIES = 2
QUERY_SECONDS = 20.0
_FAILURES = (GitHubAppError, ProtocolError, OSError, ValueError)


class UpstreamEvidence(typ.Protocol):
    """Read verified upstreams of worktrees on this machine."""

    async def worktrees(self) -> dict[str, pathlib.Path]:
        """List worktrees by session."""
        ...

    async def read(self, worktree: pathlib.Path) -> Inference | None:
        """Read one worktree's upstream, or None when Git cannot answer."""
        ...


class BranchLookup(typ.Protocol):
    """Read the newest pull request from each branch of one owner."""

    async def read(self, owner: str, upstreams: cabc.Sequence[Upstream]) -> Answers:
        """Answer what GitHub settled. Omit the rest."""
        ...


@dc.dataclass(slots=True)
class InferredPullRequests:
    """Own the evidence, caches and retention of one collector's inferences.

    For example, two sessions that track one branch share one GitHub answer.
    Without ``sources`` nothing new is inferred, and stored inferences stay.
    """

    sources: tuple[UpstreamEvidence, BranchLookup] | None = None
    clock: cabc.Callable[[], float] = time.monotonic
    checked: dict[str, float] = dc.field(default_factory=dict)
    asked: dict[Upstream, float] = dc.field(default_factory=dict)
    answers: dict[Upstream, BranchPullRequest | None] = dc.field(default_factory=dict)
    verdicts: dict[str, Inference] = dc.field(default_factory=dict)
    published: dict[str, PullRequest] = dc.field(default_factory=dict)
    paused_until: float = 0.0

    async def fill(self, catalogue: CataloguePage) -> CataloguePage:
        """Add inferred associations to a complete catalogue.

        Returns
        -------
        CataloguePage
            The same page, with a link for each session that has an inference.
        """
        missing = {
            session.id: session
            for session in catalogue.sessions
            if not session.pull_requests
        }
        self.published = {
            key: link for key, link in self.published.items() if key in missing
        }
        self.verdicts = {}
        if self.sources is not None:
            evidence, lookup = self.sources
            self.verdicts = await self._upstreams(evidence, missing)
            await self._refresh(lookup, missing)
        self.verdicts = {
            key: self._settled(verdict) for key, verdict in self.verdicts.items()
        }
        return dc.replace(
            catalogue,
            sessions=[
                self._filled(session) if session.id in missing else session
                for session in catalogue.sessions
            ],
        )

    def retained(
        self, session: DiscoveredSession, persisted: cabc.Iterable[PullRequest]
    ) -> DiscoveredSession:
        """Restore a stored inference that no evidence contradicts.

        This covers the first catalogue after a restart, and partial pages.

        Returns
        -------
        DiscoveredSession
            The session, with its last inferred link if that still stands.
        """
        if session.pull_requests:
            return session
        kept = next(
            (
                request
                for request in persisted
                if request.inferred_from is not None
                and self._stands(session.id, request.inferred_from)
            ),
            None,
        )
        return session if kept is None else _linked(session, kept)

    def note(self, entry: CatalogueEntry) -> None:
        """Remember a published inference, so that its status stays current."""
        inferred = [r for r in entry.pull_requests if r.inferred_from is not None]
        if inferred:
            self.published[entry.session_id] = inferred[0]
        else:
            self.published.pop(entry.session_id, None)

    async def _upstreams(
        self,
        evidence: UpstreamEvidence,
        missing: cabc.Mapping[str, DiscoveredSession],
    ) -> dict[str, Inference]:
        """Read upstreams for unassociated sessions with a worktree here.

        Returns
        -------
        dict
            No entry for a session whose upstream is unknown.
        """
        if not missing:
            return {}
        here = await evidence.worktrees()
        self.checked = {key: at for key, at in self.checked.items() if key in here}
        chosen = sorted(
            here.keys() & missing.keys(),
            key=lambda key: (self.checked.get(key, 0.0), missing[key].is_archived, key),
        )
        verdicts: dict[str, Inference] = {}
        # One Git process at a time leaves the machine to its agents.
        deadline = self.clock() + WORKTREES_SECONDS
        for key in chosen[:MAX_WORKTREES]:
            if (now := self.clock()) >= deadline:
                break
            self.checked[key] = now
            verdict = await evidence.read(here[key])
            if verdict is not None:
                verdicts[key] = verdict
        return verdicts

    async def _refresh(
        self, lookup: BranchLookup, missing: cabc.Mapping[str, DiscoveredSession]
    ) -> None:
        """Ask GitHub about branches that were not asked about recently."""
        ages: dict[Upstream, float] = {}
        for key, verdict in self.verdicts.items():
            if (upstream := verdict.upstream) is None:
                continue
            limit = (
                ARCHIVED_ANSWER_SECONDS if missing[key].is_archived else ANSWER_SECONDS
            )
            ages[upstream] = min(limit, ages.get(upstream, limit))
        now = self.clock()
        self._forget(now)
        never = -ARCHIVED_ANSWER_SECONDS
        due = [
            upstream
            for upstream, limit in ages.items()
            if now - self.asked.get(upstream, now + never) >= limit
        ]
        if due and now >= self.paused_until:
            due.sort(key=lambda upstream: self.asked.get(upstream, now + never))
            await self._ask(lookup, due)

    def _forget(self, now: float) -> None:
        """Drop branches that nothing has asked about for two days."""
        oldest = now - 2 * ARCHIVED_ANSWER_SECONDS
        self.asked = {key: at for key, at in self.asked.items() if at > oldest}
        self.answers = {
            key: found for key, found in self.answers.items() if key in self.asked
        }

    async def _ask(self, lookup: BranchLookup, due: list[Upstream]) -> None:
        """Send a bounded number of queries, and stop at the first refusal."""
        owners: dict[str, list[Upstream]] = {}
        for upstream in due:
            owners.setdefault(upstream.repository.partition("/")[0], []).append(
                upstream
            )
        batches = (
            (owner, batch)
            for owner, branches in owners.items()
            for batch in itertools.batched(branches, BRANCHES_PER_QUERY, strict=False)
        )
        for owner, batch in itertools.islice(batches, MAX_QUERIES):
            try:
                async with asyncio.timeout(QUERY_SECONDS):
                    self.answers |= await lookup.read(owner, batch)
            except GitHubRateLimitError as error:
                delay = error.retry_after_seconds
                pause = RATE_LIMIT_SECONDS if delay is None else delay
                self.paused_until = self.clock() + max(pause, MIN_PAUSE_SECONDS)
                LOGGER.warning("Inferred PR lookup paused category=rate_limited")
                return
            except _FAILURES as error:
                category = failure_category(error)
                LOGGER.warning(f"Inferred PR lookup unavailable category={category}")
            # A failed or unsettled branch waits its turn again, so that it
            # cannot keep other owners out of the few queries of each pass.
            self.asked |= dict.fromkeys(batch, self.clock())

    def _settled(self, verdict: Inference) -> Inference:
        """Combine one upstream with its last answer.

        An old answer still stands when a refresh fails.

        Returns
        -------
        Inference
            Unchanged without an upstream or an answer.
        """
        if verdict.upstream is None:
            return verdict
        if verdict.upstream not in self.answers:
            return verdict
        found = self.answers[verdict.upstream]
        return verdict._replace(found=found, is_confirmed=True)

    def _stands(self, session_id: str, inferred_from: str) -> bool:
        """Decide whether an earlier inference survives the current evidence.

        Returns
        -------
        bool
            True without any verdict, for example after a worktree's removal.
        """
        verdict = self.verdicts.get(session_id)
        return verdict is None or verdict.keeps(inferred_from)

    def _filled(self, session: DiscoveredSession) -> DiscoveredSession:
        """Link one unassociated session to its inferred or last published PR.

        Returns
        -------
        DiscoveredSession
            Unchanged without an inference.
        """
        match self.verdicts.get(session.id):
            case Inference(upstream=Upstream() as upstream, found=found) if found:
                link = PullRequestSummary(
                    url=found.url, status=found.status, inferred_from=upstream.label
                )
                return dc.replace(session, pull_requests=[link])
            case _:
                known = self.published.get(session.id)
                return self.retained(session, () if known is None else (known,))


def _linked(session: DiscoveredSession, request: PullRequest) -> DiscoveredSession:
    """Restore one published inference as a catalogue association.

    Returns
    -------
    DiscoveredSession
        A copy that lists the pull request with its last known status.
    """
    link = PullRequestSummary(
        url=request.url, status=request.status, inferred_from=request.inferred_from
    )
    return dc.replace(session, pull_requests=[link])
