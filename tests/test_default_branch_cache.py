"""Verify bounded repository default-branch caching and GraphQL deduplication."""

import collections
import typing as typ

import hypothesis as hyp
import pytest
from hypothesis import strategies as st
from test_github_pr_support import (
    assert_default_branch_query_cache,
    install_scripted_queries,
)

from ishiban.default_branch_cache import DefaultBranchCache, SharedDefaultBranchFact
from ishiban.github_pr import PullRequestLookupResult, read_pull_requests

if typ.TYPE_CHECKING:
    import pathlib

PR_ONE = "https://github.com/Example/Project/pull/1"
PR_TWO = "https://github.com/example/project/pull/2"
PR_THREE = "https://github.com/example/project/pull/3"

_SCRIPTED_RESPONSES: list[dict[str, typ.Any]] = [
    {
        "data": {
            "p0": {
                "defaultBranchRef": {"name": "master"},
                "pullRequest": None,
            },
            "p1": {
                "pullRequest": {
                    "title": "Second PR",
                    "state": "OPEN",
                    "isDraft": False,
                    "baseRefName": "main",
                }
            },
        }
    },
    {
        "data": {
            "p0": {
                "pullRequest": {
                    "title": "Third PR",
                    "state": "OPEN",
                    "isDraft": False,
                    "baseRefName": "master",
                }
            }
        }
    },
    {
        "data": {
            "p0": {
                "defaultBranchRef": {"name": "main"},
                "pullRequest": {
                    "title": "Third PR after rename",
                    "state": "OPEN",
                    "isDraft": False,
                    "baseRefName": "main",
                },
            }
        }
    },
]


def _remember_discovered(
    result: PullRequestLookupResult, cache: DefaultBranchCache
) -> PullRequestLookupResult:
    """Apply a lookup result's observed defaults as the collector would.

    Returns
    -------
    PullRequestLookupResult
        The same lookup result, after the caller's cache write.
    """
    for repository, branch in (result.default_branches or {}).items():
        cache.remember(repository, branch)
    return result


def test_cache_get_does_not_record_a_use() -> None:
    """A lookup leaves recency and the use time unchanged."""
    now = 100.0
    cache = DefaultBranchCache(clock=lambda: 0.0, wall_clock=lambda: now)
    cache.remember("example/one", "main")

    now = 200.0
    assert cache.get("example/one") == "main", "The lookup must return the value."
    assert cache.facts()["example/one"] == SharedDefaultBranchFact(
        "main", 100.0, 100.0
    ), "A lookup must not record a use."

    assert cache.get("example/one") == "main", "An explicit use must see the value."
    cache.record_use("example/one")
    assert cache.facts()["example/one"] == SharedDefaultBranchFact(
        "main", 100.0, 200.0
    ), "An explicit use must update only the use time."


def test_default_cache_reports_only_fixed_bounded_outcomes() -> None:
    """Process-local diagnostics count outcomes without retaining repository labels."""
    now = 0.0
    cache = DefaultBranchCache(clock=lambda: now, ttl_seconds=10.0, capacity=2)
    assert cache.get("private/missing") is None, "A cold read is a miss."
    cache.remember("private/one", "main")
    assert cache.get("private/one") == "main", "A fresh read is a hit."
    now = 11.0
    assert cache.get("private/one") is None, "An old entry reports expiry."
    cache.remember("private/two", "main")
    cache.remember("private/three", "main")
    cache.remember("private/four", "main")
    counts = cache.outcome_counts()
    assert set(counts) == {
        "default_branch_cache.hit",
        "default_branch_cache.miss",
        "default_branch_cache.expired",
        "default_branch_cache.evicted",
    }, "Only the four fixed outcome labels are exposed."
    assert counts["default_branch_cache.hit"] == 1, "Fresh reads count once."
    assert counts["default_branch_cache.miss"] == 1, "Cold reads count once."
    assert counts["default_branch_cache.expired"] >= 1, (
        "Expiry is counted without exposing the expired repository."
    )
    assert counts["default_branch_cache.evicted"] == 1, (
        "Capacity eviction is counted without exposing the evicted repository."
    )
    assert "private" not in repr(counts), "Diagnostic snapshots cannot retain keys."


def test_default_branch_cache_honours_ttl_lru_and_preserves_known_values() -> None:
    """Cache keys are case-insensitive, bounded by LRU, and expire on TTL."""
    now = 100.0
    cache = DefaultBranchCache(clock=lambda: now, ttl_seconds=60.0, capacity=2)

    cache.remember("Example/One", "main")
    cache.remember("example/two", "master")
    assert cache.get("example/one") == "main", "Use must normalize repository casing."
    cache.record_use("example/one")

    cache.remember("example/one", None)
    cache.remember("example/one", "   ")
    assert cache.get("example/one") == "main", (
        "Missing or blank values must not overwrite a verified default branch."
    )

    cache.remember("example/three", "develop")
    assert cache.get("example/two") is None, (
        "Exceeding capacity must evict the least recently used repository."
    )
    assert cache.get("example/one") == "main", (
        "A touched repository must survive LRU eviction."
    )
    assert cache.get("example/three") == "develop", (
        "The newest repository must remain cached."
    )

    now = 160.0
    assert cache.get("example/one") is None, (
        "An entry must expire when the monotonic clock reaches its TTL."
    )


@pytest.mark.asyncio
async def test_read_pull_requests_deduplicates_and_reuses_cached_default_branch(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Query defaultBranchRef once per uncached repo and skip while fresh."""
    log_path = install_scripted_queries(tmp_path, monkeypatch, _SCRIPTED_RESPONSES)

    now = 10.0
    cache = DefaultBranchCache(clock=lambda: now, ttl_seconds=60.0)

    first = _remember_discovered(
        await read_pull_requests([PR_ONE, PR_TWO], default_branches=cache), cache
    )
    second = _remember_discovered(
        await read_pull_requests([PR_THREE], default_branches=cache), cache
    )
    now = 70.0
    third = _remember_discovered(
        await read_pull_requests([PR_THREE], default_branches=cache), cache
    )

    queries = log_path.read_text(encoding="utf-8").splitlines()
    assert_default_branch_query_cache(queries)
    assert queries[2].count("defaultBranchRef{name}") == 1, (
        "Expired repositories must re-query defaultBranchRef."
    )
    assert first.records[PR_TWO].default_branch_name == "master", (
        "A sibling PR must inherit defaultBranchRef even if p0's PR was null."
    )
    assert second.records[PR_THREE].default_branch_name == "master", (
        "Subsequent calls within TTL must attach the cached default branch."
    )
    assert third.records[PR_THREE].default_branch_name == "main", (
        "Refreshing after TTL expiry must pick up a changed default branch."
    )


@pytest.mark.asyncio
async def test_read_pull_requests_reports_defaults_without_mutating_cache(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The read path reports discovered defaults but leaves writes to its caller."""
    install_scripted_queries(tmp_path, monkeypatch, _SCRIPTED_RESPONSES)
    cache = DefaultBranchCache(clock=lambda: 10.0, ttl_seconds=60.0)

    result = await read_pull_requests([PR_ONE, PR_TWO], default_branches=cache)

    assert result.default_branches == {"example/project": "master"}, (
        "The lookup result must carry the default branch it observed."
    )
    assert cache.get("example/project") is None, (
        "Reading PR facts must not populate the caller's cache."
    )


_CACHE_KEYS = st.sampled_from([
    "example/one",
    "example/two",
    "example/three",
    "example/four",
])
_CACHE_VALUES = st.one_of(
    st.none(), st.sampled_from(["", "   ", "main", "master", "develop"])
)
_CACHE_ADVANCES = st.floats(
    min_value=0,
    max_value=20,
    allow_nan=False,
    allow_infinity=False,
)
_CACHE_TTL_SECONDS = 10.0
_CACHE_CAPACITY = 3


class _CacheOperation(typ.NamedTuple):
    """Describe one generated cache read, write or clock advance."""

    kind: str
    key: str
    value: str | None = None
    seconds: float = 0.0


@st.composite
def _cache_operations(draw: st.DrawFn) -> list[_CacheOperation]:
    """Draw a bounded sequence of cache operations.

    Returns
    -------
    list[_CacheOperation]
        Operations in execution order.
    """
    operations: list[_CacheOperation] = []
    for _ in range(draw(st.integers(min_value=0, max_value=30))):
        kind = draw(st.sampled_from(["remember", "get", "advance"]))
        key = draw(_CACHE_KEYS)
        match kind:
            case "remember":
                operations.append(_CacheOperation(kind, key, draw(_CACHE_VALUES)))
            case "get":
                operations.append(_CacheOperation(kind, key))
            case _:
                operations.append(
                    _CacheOperation(kind, key, seconds=draw(_CACHE_ADVANCES))
                )
    return operations


def _model_prune_expired(
    model: collections.OrderedDict[str, tuple[str, float]], now: float
) -> None:
    """Remove every expired entry from the independent cache model."""
    for key in [key for key, (_, expires_at) in model.items() if expires_at <= now]:
        del model[key]


def _model_remember(
    model: collections.OrderedDict[str, tuple[str, float]],
    operation: _CacheOperation,
    now: float,
) -> None:
    """Apply one generated write to the independent cache model."""
    normalized = operation.key.lower()
    trimmed = (operation.value or "").strip()
    if not trimmed:
        return
    _model_prune_expired(model, now)
    model[normalized] = (trimmed, now + _CACHE_TTL_SECONDS)
    model.move_to_end(normalized)
    while len(model) > _CACHE_CAPACITY:
        model.popitem(last=False)


def _model_get(
    model: collections.OrderedDict[str, tuple[str, float]], key: str, now: float
) -> str | None:
    """Return the fresh value for one model use and update its recency.

    Returns
    -------
    str or None
        The fresh cached name, or ``None`` for a missing or expired key.
    """
    _model_prune_expired(model, now)
    normalized = key.lower()
    entry = model.get(normalized)
    if entry is None:
        return None
    name, _ = entry
    model.move_to_end(normalized)
    return name


@hyp.given(operations=_cache_operations())
def test_default_branch_cache_matches_operation_model(
    operations: list[_CacheOperation],
) -> None:
    """Generated operations match the capacity, LRU and TTL model."""
    now = [0.0]
    cache = DefaultBranchCache(
        clock=lambda: now[0],
        ttl_seconds=_CACHE_TTL_SECONDS,
        capacity=_CACHE_CAPACITY,
    )
    model: collections.OrderedDict[str, tuple[str, float]] = collections.OrderedDict()

    for operation in operations:
        match operation.kind:
            case "remember":
                _model_remember(model, operation, now[0])
                cache.remember(operation.key, operation.value)
            case "get":
                expected = _model_get(model, operation.key, now[0])
                assert cache.get(operation.key) == expected, (
                    "A cache use must match the fresh-value model."
                )
                cache.record_use(operation.key)
            case _:
                now[0] += operation.seconds
        assert set(cache._entries) == set(model), (
            "The cache must hold exactly the model's live keys."
        )
        assert len(cache._entries) <= _CACHE_CAPACITY, (
            "The cache must not exceed its configured capacity."
        )

    observed = {
        key: (entry.name, entry.expires_at) for key, entry in cache._entries.items()
    }
    assert observed == dict(model), (
        "The cache must match the independent capacity, LRU and TTL model."
    )
