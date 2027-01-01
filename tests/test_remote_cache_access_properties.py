"""Verify access reconciliation against a model of its documented rule.

The model covers every cached repository, linked or not, because the function
decides them all. A ``None`` answer keeps the last known row. Proven access
clears a ``not_installed`` sync watermark and keeps other sync errors. A refusal
purges the issue text and sync state of a private repository only.
"""

import asyncio
import dataclasses as dc
import itertools
import pathlib
import tempfile
import typing as typ

import pytest
import sqlalchemy as sa
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from ishiban.github_facts import IssueFacts, RepositoryAccess
from ishiban.storage.remote_cache import (
    DEFAULT_GITHUB_HOST,
    RemoteCacheStore,
    SyncWatermark,
)
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_queries import (
    CachedInstallationWrite,
    CachedRepositoryWrite,
    upsert_installation,
    upsert_issues,
    upsert_repository,
)
from ishiban.storage.remote_cache_repositories import reconcile_repository_access
from ishiban.storage.remote_cache_watermarks import put_watermark
from ishiban.studio_lody_rows import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_WS = "ws-1"
_NOW = "2026-12-11T21:00:00Z"
_LATER = "2026-12-11T22:00:00Z"
_INSTALLATION = 101
_POOL = ("team/alpha", "team/beta", "team/gamma", "team/delta")
_SETTINGS = settings(
    max_examples=30,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
_SNAPSHOT = sa.text(
    "SELECT r.repository, r.access_status, r.installation_id, "
    "(SELECT count(*) FROM github_issues gi "
    " WHERE gi.github_host = r.github_host "
    "   AND gi.repository = r.repository) AS issue_count, "
    # Only watermarks this module seeds are read, so NULL means no row.
    "(SELECT w.last_error_category FROM sync_watermarks w "
    " WHERE w.resource_kind = 'github_issues_list' "
    "   AND w.scope_key = r.repository) AS watermark "
    "FROM github_repositories r WHERE r.github_host = :host"
)


@dc.dataclass(frozen=True, slots=True)
class _Spec:
    """One cached repository, its prior state and the answer it receives."""

    is_private: bool
    is_linked: bool
    prior_status: str
    watermark: str | None
    answer: str | None


@dc.dataclass(frozen=True, slots=True)
class _CacheRow:
    """The stored facts that the properties compare for one repository."""

    access_status: str
    installation_id: int | None
    issue_count: int
    watermark: str | None


_SPEC = st.builds(
    _Spec,
    is_private=st.booleans(),
    is_linked=st.booleans(),
    prior_status=st.sampled_from(("accessible", "not_installed")),
    watermark=st.sampled_from((None, "not_installed", "rate_limited")),
    answer=st.sampled_from((None, "accessible", "not_installed", "suspended")),
)
_SPECS = st.lists(_SPEC, min_size=1, max_size=len(_POOL))
# Draws can miss a transition, so every run also checks each one named here.
_TRANSITIONS = [
    _Spec(
        is_private=True,
        is_linked=False,
        prior_status="not_installed",
        watermark="not_installed",
        answer="accessible",
    ),
    _Spec(
        is_private=True,
        is_linked=True,
        prior_status="accessible",
        watermark="rate_limited",
        answer="suspended",
    ),
    _Spec(
        is_private=False,
        is_linked=True,
        prior_status="accessible",
        watermark="rate_limited",
        answer="not_installed",
    ),
    _Spec(
        is_private=True,
        is_linked=True,
        prior_status="accessible",
        watermark="not_installed",
        answer=None,
    ),
]


def _issue(repository: str) -> IssueFacts:
    """Describe one open issue whose text the purge must remove.

    Returns
    -------
    IssueFacts
        Decoded facts ready for the cache.
    """
    return IssueFacts(
        repository=repository,
        issue_number=7,
        node_id=f"I_{repository}",
        title="Plan",
        state="open",
        url=f"https://github.com/{repository}/issues/7",
        body_markdown="Cached text.",
        comment_count=0,
        created_at=_NOW,
        updated_at=_NOW,
        fetched_at=_NOW,
    )


def _prior_row(spec: _Spec) -> _CacheRow:
    """Return the row that seeding stores before reconciliation runs.

    Returns
    -------
    _CacheRow
        The prior access, installation, one issue and watermark.
    """
    is_accessible = spec.prior_status == "accessible"
    return _CacheRow(
        access_status=spec.prior_status,
        installation_id=_INSTALLATION if is_accessible else None,
        issue_count=1,
        watermark=spec.watermark,
    )


def _expected_row(spec: _Spec) -> _CacheRow:
    """Apply the documented rule to one prior row.

    Returns
    -------
    _CacheRow
        The row the reconciliation must leave behind.
    """
    prior = _prior_row(spec)
    if spec.answer is None:
        return prior
    if spec.answer == "accessible":
        # Rate limits and other sync errors wait for their own retry.
        watermark = None if prior.watermark == "not_installed" else prior.watermark
        return _CacheRow("accessible", _INSTALLATION, prior.issue_count, watermark)
    if spec.is_private:
        # A private refusal purges the issue text along with its sync state.
        return _CacheRow(spec.answer, None, 0, None)
    return _CacheRow(spec.answer, None, prior.issue_count, prior.watermark)


def _expected_purge(specs: cabc.Sequence[_Spec]) -> int:
    """Count the private repositories whose access the answers refused.

    Returns
    -------
    int
        Number of text rows the model expects the function to delete.
    """
    return sum(
        1
        for spec in specs
        if spec.is_private and spec.answer not in {None, "accessible"}
    )


def _decision(answer: str | None) -> RepositoryAccess | None:
    """Translate one scripted answer into the value GitHub would return.

    Returns
    -------
    RepositoryAccess | None
        ``None`` for no answer, otherwise the access decision.
    """
    match answer:
        case None:
            return None
        case "accessible":
            return RepositoryAccess(_INSTALLATION, "accessible")
        case refusal:
            return RepositoryAccess(None, refusal)


async def _put_issue_watermark(
    store: RemoteCacheStore, repository: str, category: str
) -> None:
    """Store a failed issue-list watermark for one repository."""
    async with store.engine.begin() as conn:
        await put_watermark(
            conn,
            SyncWatermark(
                resource_kind="github_issues_list",
                scope_key=repository,
                fetched_at=_NOW,
                expires_at=_LATER,
                last_status="error",
                last_error_category=category,
                consecutive_failures=1,
                retry_after_at=None,
            ),
        )


async def _seed(store: RemoteCacheStore, specs: cabc.Sequence[_Spec]) -> None:
    """Store every repository with its issue and watermark, then link some.

    An accessible row references the installation, so that goes first. A private
    repository without proven access refuses issues, so each one starts public.
    Links come last, and they keep the access status the seeding stored.
    """
    await upsert_installation(
        store,
        CachedInstallationWrite(
            installation_id=_INSTALLATION,
            app_id=1,
            account_login="team",
            account_type="Organization",
            repository_selection="selected",
            fetched_at=_NOW,
        ),
    )
    links: list[CachedWorkspaceRepoLink] = []
    for name, spec in zip(_POOL, specs, strict=False):
        prior = _prior_row(spec)
        final = CachedRepositoryWrite(
            repository=name,
            fetched_at=_NOW,
            access_status=prior.access_status,
            installation_id=prior.installation_id,
            is_private=spec.is_private,
        )
        await upsert_repository(store, dc.replace(final, is_private=False))
        assert await upsert_issues(store, [_issue(name)]), "Store a public issue."
        await upsert_repository(store, final)
        if spec.watermark is not None:
            await _put_issue_watermark(store, name, spec.watermark)
        if spec.is_linked:
            links.append(CachedWorkspaceRepoLink(name, None, spec.is_private))
    await replace_workspace_repositories(store, _WS, links, _NOW)


async def _snapshot(store: RemoteCacheStore) -> dict[str, _CacheRow]:
    """Read the stored facts that the properties compare.

    Returns
    -------
    dict[str, _CacheRow]
        Rows keyed by repository slug.
    """
    async with store.engine.connect() as conn:
        result = await conn.execute(_SNAPSHOT, {"host": DEFAULT_GITHUB_HOST})
        rows = result.mappings().all()
    return {
        str(row["repository"]): _CacheRow(
            access_status=str(row["access_status"]),
            installation_id=row["installation_id"],
            issue_count=int(row["issue_count"]),
            watermark=row["watermark"],
        )
        for row in rows
    }


def _scripted_decider(
    specs: cabc.Sequence[_Spec], fail_at: int | None = None
) -> cabc.Callable[[str], RepositoryAccess | None]:
    """Return a decider that answers from ``specs`` and can fail on one call.

    Returns
    -------
    cabc.Callable[[str], RepositoryAccess | None]
        A callable for ``reconcile_repository_access``.
    """
    decisions = {
        name: _decision(spec.answer) for name, spec in zip(_POOL, specs, strict=False)
    }
    calls = itertools.count()

    def decide(repository: str) -> RepositoryAccess | None:
        """Answer one repository, or raise on the chosen call.

        Returns
        -------
        RepositoryAccess | None
            The scripted answer for the repository.

        Raises
        ------
        RuntimeError
            On the call numbered ``fail_at``, to simulate an interrupted write.
        """
        if next(calls) == fail_at:
            message = "interrupted"
            raise RuntimeError(message)
        return decisions[repository]

    return decide


async def _check_model(root: pathlib.Path, specs: cabc.Sequence[_Spec]) -> None:
    """Reconcile seeded rows and compare them with the documented rule."""
    store = RemoteCacheStore(root / "cache")
    await store.initialize()
    try:
        await _seed(store, specs)
        seeded = await _snapshot(store)
        assert seeded == {
            name: _prior_row(spec) for name, spec in zip(_POOL, specs, strict=False)
        }, "Seeding must store the stated prior state before reconciling."
        purged = await reconcile_repository_access(
            store, _scripted_decider(specs), _LATER
        )
        actual = await _snapshot(store)
    finally:
        await store.close()
    expected = {
        name: _expected_row(spec) for name, spec in zip(_POOL, specs, strict=False)
    }
    assert actual == expected, "Each answer must change only what the rule says."
    assert purged == _expected_purge(specs), (
        "The returned count must equal the text rows purged for private refusals."
    )


async def _check_atomicity(
    root: pathlib.Path, specs: cabc.Sequence[_Spec], fail_at: int
) -> None:
    """Fail one decision part-way and require the cache to be unchanged."""
    store = RemoteCacheStore(root / "cache")
    await store.initialize()
    try:
        await _seed(store, specs)
        before = await _snapshot(store)
        with pytest.raises(RuntimeError, match="interrupted"):
            await reconcile_repository_access(
                store, _scripted_decider(specs, fail_at), _LATER
            )
        after = await _snapshot(store)
    finally:
        await store.close()
    assert after == before, "A failed write must apply no earlier decision."


@_SETTINGS
@example(specs=_TRANSITIONS)
@given(specs=_SPECS)
def test_reconciliation_matches_the_documented_rule(specs: list[_Spec]) -> None:
    """Each answer changes only the rows that the documented rule names."""
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(_check_model(pathlib.Path(directory), specs))


@_SETTINGS
@given(specs=_SPECS, data=st.data())
def test_failed_write_applies_no_decision(
    specs: list[_Spec], data: st.DataObject
) -> None:
    """A failure on any call leaves every row and purge as it was."""
    fail_at = data.draw(
        st.integers(min_value=0, max_value=len(specs) - 1), label="fail_at"
    )
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(_check_atomicity(pathlib.Path(directory), specs, fail_at))
