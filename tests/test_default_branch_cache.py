"""Verify bounded repository default-branch caching and GraphQL deduplication."""

import collections
import sys
import typing as typ

import pytest
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from test_pull_requests import enable_fake_gh, fake_gh

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.lody import _PullRequestLookup, read_pull_requests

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


def _fake_gh_source(log_path: pathlib.Path, responses: list[dict[str, typ.Any]]) -> str:
    """Build a gh stub that logs each GraphQL query and replays one response.

    Returns
    -------
    str
        Python source for a fake ``gh`` executable.
    """
    return "\n".join([
        f"#!{sys.executable}",
        "import json",
        "import pathlib",
        "import sys",
        f"log = pathlib.Path({str(log_path)!r})",
        f"responses = {responses!r}",
        "lines = log.read_text(encoding='utf-8').splitlines() if log.exists() else []",
        "query = json.load(sys.stdin)['query']",
        "lines.append(query)",
        "log.write_text('\\n'.join(lines) + '\\n', encoding='utf-8')",
        "print(json.dumps(responses[len(lines) - 1]))",
        "",
    ])


def _install_scripted_queries(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    responses: list[dict[str, typ.Any]],
) -> pathlib.Path:
    """Install a fake gh returning the supplied responses in order.

    Returns
    -------
    pathlib.Path
        The query log written by the fake executable.
    """
    log_path = tmp_path / "queries.jsonl"
    executable = fake_gh(tmp_path, _fake_gh_source(log_path, responses))
    enable_fake_gh(monkeypatch, executable.parent)
    return log_path


def _remember_discovered(
    result: _PullRequestLookup, cache: DefaultBranchCache
) -> _PullRequestLookup:
    """Apply a lookup result's observed defaults as the collector would.

    Returns
    -------
    _PullRequestLookup
        The same lookup result, after the caller's cache write.
    """
    for repository, branch in (result.default_branches or {}).items():
        cache.remember(repository, branch)
    return result


def test_default_branch_cache_honours_ttl_lru_and_preserves_known_values() -> None:
    """Cache keys are case-insensitive, bounded by LRU, and expire on TTL."""
    now = 100.0
    cache = DefaultBranchCache(clock=lambda: now, ttl_seconds=60.0, capacity=2)

    cache.remember("Example/One", "main")
    cache.remember("example/two", "master")
    assert cache.get("example/one") == "main", (
        "Lookup must normalize repository casing and touch the entry."
    )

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
    log_path = _install_scripted_queries(tmp_path, monkeypatch, _SCRIPTED_RESPONSES)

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
    assert queries[0].count("defaultBranchRef{name}") == 1, (
        "Multiple PRs in the same repository must query defaultBranchRef once."
    )
    assert "defaultBranchRef" not in queries[1], (
        "Cached repositories must omit defaultBranchRef from subsequent queries."
    )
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
    _install_scripted_queries(tmp_path, monkeypatch, _SCRIPTED_RESPONSES)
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
_CACHE_TTL_SECONDS = 10.0
_CACHE_CAPACITY = 3


class _DefaultBranchCacheMachine(RuleBasedStateMachine):
    """Exercise capacity, LRU, TTL and non-overwrite rules against a model."""

    def __init__(self) -> None:
        """Start with an empty cache and a zero injected monotonic clock."""
        super().__init__()
        self.now = 0.0
        self.cache = DefaultBranchCache(
            clock=lambda: self.now,
            ttl_seconds=_CACHE_TTL_SECONDS,
            capacity=_CACHE_CAPACITY,
        )
        self.model: collections.OrderedDict[str, tuple[str, float]] = (
            collections.OrderedDict()
        )

    @rule(key=_CACHE_KEYS, value=_CACHE_VALUES)
    def remember(self, key: str, value: str | None) -> None:
        """Store a value exactly as the documented cache policy should."""
        normalized = key.lower()
        trimmed = (value or "").strip()
        if not trimmed:
            return
        self.model[normalized] = (trimmed, self.now + _CACHE_TTL_SECONDS)
        self.model.move_to_end(normalized)
        while len(self.model) > _CACHE_CAPACITY:
            self.model.popitem(last=False)
        self.cache.remember(key, value)

    @rule(key=_CACHE_KEYS)
    def get(self, key: str) -> None:
        """Return the fresh value and update LRU recency."""
        normalized = key.lower()
        entry = self.model.get(normalized)
        expected: str | None = None
        if entry is not None:
            name, expires_at = entry
            if expires_at <= self.now:
                del self.model[normalized]
            else:
                self.model.move_to_end(normalized)
                expected = name
        assert self.cache.get(key) == expected, (
            "A cache read must match the fresh-value and LRU model."
        )

    @rule(
        seconds=st.floats(
            min_value=0,
            max_value=20,
            allow_nan=False,
            allow_infinity=False,
        )
    )
    def advance(self, seconds: float) -> None:
        """Move the injected monotonic clock without touching the cache."""
        self.now += seconds

    @invariant()
    def capacity_is_bounded(self) -> None:
        """Keep the cache within its configured capacity."""
        assert len(self.cache._entries) <= _CACHE_CAPACITY, (
            "The cache must not exceed its configured capacity."
        )

    @invariant()
    def model_matches_cache_contents(self) -> None:
        """Names and expiries match the independent ordered-dictionary model."""
        observed = {
            key: (entry.name, entry.expires_at)
            for key, entry in self.cache._entries.items()
        }
        assert observed == dict(self.model), (
            "The cache must match the independent capacity, LRU and TTL model."
        )


TestDefaultBranchCacheMachine = _DefaultBranchCacheMachine.TestCase
