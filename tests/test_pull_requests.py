"""Exercise PR enrichment lifecycle and subprocess failure boundaries."""

import asyncio
import os
import sqlite3
import sys
import typing as typ
from unittest import mock

import pytest
from sqlalchemy.exc import OperationalError

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_catalogue import cached_pull_requests
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import CatalogueEntry, PullRequest, PullRequestStackFacts
from ishiban.github_pr import PullRequestLookupResult
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import PullRequestSummary as RawPR
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.default_branch_cache import SharedDefaultBranchFact
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.storage import Store

PR_URL = "https://github.com/example/project/pull/1"
OBSOLETE_PR_URL = "https://github.com/example/project/pull/2"


class RecordingStore:
    """Capture catalogue writes made by the collector."""

    workspace_id = "workspace"

    def __init__(self) -> None:
        """Start without any catalogue writes recorded."""
        self.entries: list[CatalogueEntry] = []
        self.defaults_written: dict[str, SharedDefaultBranchFact] = {}

    async def catalogue(self, entry: CatalogueEntry, generation: int) -> int | None:
        """Record an entry; for example, retain its terminal PR status.

        Returns
        -------
        int
            A stable sentinel cursor for the recorded entry.
        """
        self.entries.append(entry)
        return 1

    async def catalogue_facts(self, session_id: str) -> PersistedCatalogueFacts | None:
        """Return no prior facts for a fresh capture-test reconciliation.

        Returns
        -------
        None
            No persisted catalogue facts are available to the capture store.
        """
        _ = session_id
        return None

    async def repository_defaults(self) -> dict[str, SharedDefaultBranchFact]:
        """Return no shared defaults; the capture store holds catalogue rows.

        Returns
        -------
        dict[str, SharedDefaultBranchFact]
            An empty shared-default map.
        """
        return {}

    async def remember_repository_defaults(
        self, values: dict[str, SharedDefaultBranchFact]
    ) -> None:
        """Record published defaults for shared-recency assertions."""
        for repository, fact in values.items():
            self.defaults_written[repository] = fact


def fake_gh(directory: pathlib.Path, source: str) -> pathlib.Path:
    """Install a temporary executable that supplies controlled GraphQL output.

    Returns
    -------
    pathlib.Path
        The executable path placed at the front of PATH by each test.
    """
    executable = directory / "gh"
    executable.write_text(source, encoding="utf-8")
    executable.chmod(0o700)
    return executable


def enable_fake_gh(monkeypatch: pytest.MonkeyPatch, directory: pathlib.Path) -> None:
    """Put one temporary executable ahead of the user's normal PATH."""
    current_path = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", os.pathsep.join([str(directory), current_path]))


def make_catalogue(urls: list[str], status: str = "open") -> Catalogue:
    """Create one bounded association per URL for collector reconciliation.

    Returns
    -------
    Catalogue
        A successful catalogue containing the supplied PR associations.
    """
    return Catalogue(
        ok=True,
        workspace_id="workspace",
        sessions=[
            RawSession(
                id=f"session-{index}",
                pull_requests=[RawPR(url=url, status=status)],
            )
            for index, url in enumerate(urls)
        ],
    )


@pytest.mark.asyncio
async def test_collector_forwards_family_link_without_inventing_parent_prs() -> None:
    """The child link is read-only metadata; PR evidence stays on its source."""
    store = RecordingStore()
    collector = Collector.primary(
        typ.cast("Store", store), "workspace", options=CollectorOptions(github=False)
    )
    await collector.reconcile(
        Catalogue(
            ok=True,
            workspace_id="workspace",
            sessions=[
                RawSession(id="root", pull_requests=[RawPR(url=PR_URL)]),
                RawSession(
                    id="child",
                    parent_session_id="root",
                    created_at="2026-11-05T14:55:35.407Z",
                ),
            ],
        )
    )
    child = next(entry for entry in store.entries if entry.session_id == "child")
    assert child.parent_session_id == "root", (
        "The collector must preserve the Lody catalogue's child link."
    )
    assert child.created_at == "2026-11-05T14:55:35.407Z", (
        "Child creation time must not become a collector observation timestamp."
    )
    assert child.pull_requests == [], (
        "The collector must not copy root PR evidence into the child record."
    )


def _collector_with_cached_pr(
    *requests: PullRequest,
) -> tuple[RecordingStore, Collector]:
    """Seed cached PR facts; for example, test later catalogue transitions.

    Returns
    -------
    tuple[RecordingStore, Collector]
        A capture store and the collector seeded with the supplied PR facts.
    """
    store = RecordingStore()
    collector = Collector.primary(
        typ.cast("Store", store), "workspace", options=CollectorOptions(github=False)
    )
    for request in requests:
        collector.enrichment.pr_cache[request.url] = request
    return store, collector


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_site", ["catalogue_facts", "catalogue"])
async def test_reconcile_prunes_enrichment_before_storage_failure(
    failure_site: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Obsolete PR and stack facts are dropped before a fallible store call."""
    store, collector = _collector_with_cached_pr(
        PullRequest(url=PR_URL, status="open"),
        PullRequest(url=OBSOLETE_PR_URL, status="open"),
    )
    collector.enrichment.pr_stack_cache[PR_URL] = PullRequestStackFacts(
        repository="example/project",
        base_ref_name="main",
        head_ref_name="feature/current",
        is_same_repository=True,
    )
    collector.enrichment.pr_stack_cache[OBSOLETE_PR_URL] = PullRequestStackFacts(
        repository="example/project",
        base_ref_name="main",
        head_ref_name="feature/obsolete",
        is_same_repository=True,
    )
    failure = OperationalError(failure_site, {}, sqlite3.OperationalError("locked"))
    monkeypatch.setattr(store, failure_site, mock.AsyncMock(side_effect=failure))

    with pytest.raises(StorageUnavailableError):
        await collector.reconcile(make_catalogue([PR_URL]))

    assert set(collector.enrichment.pr_cache) == {PR_URL}, (
        "A failed storage operation must not retain obsolete PR facts."
    )
    assert set(collector.enrichment.pr_stack_cache) == {PR_URL}, (
        "A failed storage operation must not retain obsolete stack facts."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("catalogue_status", "expected_stage"),
    [("merged", "merged"), ("closed", "closed")],
)
@pytest.mark.parametrize("cached_status", ["open", "draft"])
async def test_terminal_catalogue_status_replaces_cached_active_status(
    catalogue_status: str,
    expected_stage: str,
    cached_status: str,
) -> None:
    """A fresh terminal catalogue status wins while the known title survives."""
    store, collector = _collector_with_cached_pr(
        PullRequest(url=PR_URL, status=cached_status, title="Plan: keep this title")
    )

    await collector.reconcile(make_catalogue([PR_URL], catalogue_status))

    request = store.entries[0].pull_requests[0]
    assert request.status == catalogue_status, (
        "Fresh terminal catalogue facts must supersede a cached active status."
    )
    assert request.title == "Plan: keep this title", (
        "A terminal transition must preserve a previously observed PR title."
    )
    assert store.entries[0].stage == expected_stage, (
        "Workflow classification must follow the current terminal PR evidence."
    )


def test_invalid_pr_url_remains_unknown() -> None:
    """Untrusted links never inherit cached facts or a catalogue lifecycle."""
    untrusted = "https://example.invalid/pull/1"
    session = RawSession(id="s", pull_requests=[RawPR(url=untrusted, status="merged")])
    cache = {untrusted: PullRequest(url=untrusted, status="open", title="Cached")}

    assert cached_pull_requests(session, cache, DefaultBranchCache()) == [
        PullRequest(url="", status="unknown")
    ], "Untrusted URLs must not gain a known lifecycle or an actionable link."


@pytest.mark.asyncio
async def test_invalid_association_prevents_stage_in_collector_projection() -> None:
    """A valid draft cannot hide an invalid association during reconciliation."""
    store, collector = _collector_with_cached_pr(
        PullRequest(url=PR_URL, status="draft", title="Build")
    )
    catalogue = Catalogue(
        ok=True,
        workspace_id="workspace",
        sessions=[
            RawSession(
                id="session-with-incomplete-prs",
                pull_requests=[
                    RawPR(url=PR_URL, status="draft"),
                    RawPR(url="https://example.invalid/pull/2", status="open"),
                ],
            ),
        ],
    )

    await collector.reconcile(catalogue)

    entry = store.entries[0]
    assert entry.stage == "unclassified", (
        "A rejected URL must not allow the remaining draft to define a stage."
    )
    assert [pr.status for pr in entry.pull_requests] == ["draft", "unknown"], (
        "The projected associations must retain the source uncertainty."
    )


@pytest.mark.asyncio
async def test_collector_records_catalogue_uses_before_enrichment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reused default survives an enrichment discovery at capacity."""
    wall = [100.0]
    cache = DefaultBranchCache(
        clock=lambda: 10.0,
        wall_clock=lambda: wall[0],
        ttl_seconds=600.0,
        capacity=2,
    )
    cache.remember("example/a", "main")
    cache.remember("example/b", "main")
    store = RecordingStore()
    collector = Collector.primary(
        typ.cast("Store", store),
        "workspace",
        options=CollectorOptions(default_branches=cache),
    )

    async def discover_c(urls: list[str]) -> PullRequestLookupResult:
        """Return one discovered default and no records.

        Returns
        -------
        PullRequestLookupResult
            Empty records and one newly observed repository default.
        """
        _ = urls
        await asyncio.sleep(0)
        return PullRequestLookupResult(
            records={}, is_partial=False, default_branches={"example/c": "main"}
        )

    monkeypatch.setattr(collector, "_lookup_pull_requests", discover_c)
    wall[0] = 200.0
    catalogue = make_catalogue([
        "https://github.com/example/a/pull/1",
        "https://github.com/example/c/pull/1",
    ])

    await collector.reconcile(catalogue)

    assert cache.get("example/a") == "main", (
        "The catalogue's cached default must be used before enrichment inserts C."
    )
    assert cache.get("example/c") == "main", "The discovered default must be cached."
    assert "example/b" not in cache.facts(), (
        "The unused repository must be the one evicted at capacity."
    )
    assert store.defaults_written["example/a"].last_used_at == pytest.approx(200.0), (
        "Persistence must include the use recorded before enrichment."
    )


@pytest.mark.asyncio
async def test_failed_middle_batch_preserves_surrounding_results_and_warning(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed forty-item batch does not discard earlier or later batches."""
    counter_path = tmp_path / "calls"
    source = "\n".join([
        f"#!{sys.executable}",
        "import json",
        "import pathlib",
        "import sys",
        "sys.stdin.read()",
        f"counter = pathlib.Path({str(counter_path)!r})",
        "call = int(counter.read_text() or '0') + 1 if counter.exists() else 1",
        "counter.write_text(str(call))",
        "if call == 2:",
        "    print('credential-like diagnostic', file=sys.stderr)",
        "    raise SystemExit(1)",
        "alias_count = 40 if call == 1 else 1",
        "pr = {'title': f'batch-{call}', 'state': 'OPEN', 'isDraft': False}",
        (
            "payload = {'data': {f'p{index}': {'pullRequest': pr} "
            "for index in range(alias_count)}}"
        ),
        "print(json.dumps(payload))",
        "",
    ])
    executable = fake_gh(tmp_path, source)
    enable_fake_gh(monkeypatch, executable.parent)
    urls = sorted(
        f"https://github.com/example/project/pull/{index + 1}" for index in range(81)
    )
    store = RecordingStore()
    collector = Collector.primary(typ.cast("Store", store), "workspace")

    await collector._enrich_prs(make_catalogue(urls))

    assert collector.enrichment.pr_cache[urls[0]].title == "batch-1", (
        "A later batch failure must not discard earlier successful facts."
    )
    assert urls[40] not in collector.enrichment.pr_cache, (
        "A failed batch must not fabricate records for inaccessible associations."
    )
    assert collector.enrichment.pr_cache[urls[80]].title == "batch-3", (
        "A failed batch must not prevent later batches from being queried."
    )
    assert collector.enrichment.enrichment_error is not None, (
        "Partial enrichment must remain visible as a collector health warning."
    )
    assert "credential-like diagnostic" not in collector.enrichment.enrichment_error, (
        "The source warning must never expose the CLI's raw diagnostic."
    )
