"""Exercise the bounded GitHub PR lookup adapter and its failure boundaries."""

import asyncio
import datetime as dt
import json
import typing as typ

import httpx2
import msgspec
import pytest
from diagnostic_assertions import assert_warning_contract
from test_github_pr_support import (
    assert_default_branch_query_cache,
    install_mock_github_app,
    install_scripted_queries,
)
from test_pull_requests import PR_URL

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import PullRequest
from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubHTTPError,
    GitHubNotInstalledError,
    GitHubRateLimitError,
)
from ishiban.github_pr import (
    PullRequestLookupResult,
    _LookupContext,
    _read_pr_batch,
    failure_category,
    read_pull_requests,
)
from ishiban.github_query import pr_field
from ishiban.github_translation import GitHubStackFacts, to_domain_stack_facts
from ishiban.github_transport import MAX_GITHUB_BYTES, GitHubResult
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import pathlib


def _install_raw_response(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    *,
    status_code: int = 200,
) -> None:
    """Install a mocked GitHub App returning raw GraphQL response bytes."""
    install_mock_github_app(
        monkeypatch,
        lambda _request: httpx2.Response(status_code, content=content),
    )


async def _rejected_batch_lookup(
    error_type: type[Exception], *, match: str | None = None
) -> PullRequestLookupResult:
    """Assert one rejected batch becomes a partial lookup.

    Returns
    -------
    PullRequestLookupResult
        The partial lookup produced after the rejected batch.
    """
    with pytest.raises(error_type, match=match):
        await _read_pr_batch([PR_URL], _LookupContext())
    result = await read_pull_requests([PR_URL])
    assert result.is_partial is True, "A rejected batch must become a partial lookup."
    assert result.records == {}, "Rejected output must not fabricate PR facts."
    return result


@pytest.mark.asyncio
async def test_partial_graphql_errors_preserve_valid_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The full query is well formed and partial GraphQL data stays useful."""
    expected_query = (
        'query {p0:repository(owner:"example",name:"project")'
        "{defaultBranchRef{name} pullRequest(number:1){title state isDraft "
        "baseRefName headRefName isCrossRepository mergedAt headRefOid "
        'reviews(last:10,author:"coderabbitai[bot]")'
        "{nodes{author{login} commit{oid} state}}}}}"
    )
    payload = {
        "data": {
            "p0": {
                "defaultBranchRef": {"name": "main"},
                "pullRequest": {
                    "title": "Plan: retain this record",
                    "state": "OPEN",
                    "isDraft": False,
                    "baseRefName": "prerequisite-branch",
                    "headRefName": "dependent-branch",
                    "isCrossRepository": False,
                    "mergedAt": None,
                },
            }
        },
        "errors": [{"message": "private diagnostic must not escape"}],
    }

    def graphql_handler(request: httpx2.Request) -> httpx2.Response:
        """Assert the GraphQL query matches ``expected_query`` and return payload.

        Returns
        -------
        httpx2.Response
            Partial GraphQL JSON payload with data and error markers.
        """
        assert json.loads(request.content) == {"query": expected_query}, (
            "GraphQL request payload must match the expected batched query."
        )
        return httpx2.Response(200, json=payload)

    install_mock_github_app(monkeypatch, graphql_handler)

    result = await read_pull_requests([PR_URL])

    assert result.records[PR_URL] == PullRequest(
        url=PR_URL,
        status="open",
        title="Plan: retain this record",
        base_ref_name="prerequisite-branch",
        default_branch_name="main",
    ), "Partial GraphQL errors must preserve usable typed GraphQL records."
    assert result.is_partial is True, "The retained facts must carry a partial warning."
    assert result.stack == {
        PR_URL: GitHubStackFacts(
            base_ref_name="prerequisite-branch",
            head_ref_name="dependent-branch",
            is_cross_repository=False,
            merged_at=None,
        )
    }, "Partial GraphQL success must keep typed stack evidence."
    assert "private diagnostic must not escape" not in repr(result), (
        "Raw GraphQL diagnostics must not survive in the lookup result."
    )


@pytest.mark.parametrize(
    ("is_cross_repository", "merged_at", "expected_same_repository", "has_epoch"),
    [
        (False, "2026-12-09T20:00:00Z", True, True),
        (True, None, False, False),
        (None, "not-a-timestamp", None, False),
        (False, "2026-12-09T20:00:00.250Z", True, True),
    ],
)
def test_stack_facts_translate_to_domain_values(
    *,
    is_cross_repository: bool | None,
    merged_at: str | None,
    expected_same_repository: bool | None,
    has_epoch: bool,
) -> None:
    """Adapter facts become domain-owned repository, fork and merge values."""
    facts = GitHubStackFacts(
        base_ref_name="feat/base",
        head_ref_name="feat/child",
        is_cross_repository=is_cross_repository,
        merged_at=merged_at,
    )

    translated = to_domain_stack_facts(PR_URL, facts)

    assert translated.repository == "example/project", (
        "The adapter must derive normalized repository identity."
    )
    assert translated.is_same_repository is expected_same_repository, (
        "The adapter must invert GitHub's cross-repository flag explicitly."
    )
    assert (translated.merged_at_epoch is not None) is has_epoch, (
        "Only strict ISO-8601 UTC timestamps become merge epochs."
    )
    if merged_at is not None and has_epoch:
        expected_epoch = dt.datetime.fromisoformat(merged_at).timestamp()
        assert translated.merged_at_epoch == expected_epoch, (
            "A valid merge timestamp must retain its instant."
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lifecycle_case",
    [
        ("CLOSED", True, "closed"),
        ("MERGED", True, "merged"),
        ("OPEN", True, "draft"),
    ],
)
async def test_terminal_github_state_takes_priority_over_draft_flag(
    monkeypatch: pytest.MonkeyPatch,
    lifecycle_case: tuple[str, bool, str],
) -> None:
    """GitHub terminal state wins, while open draft PRs remain drafts."""
    state, is_draft, expected_status = lifecycle_case
    payload = {
        "data": {
            "p0": {
                "pullRequest": {
                    "title": "Late draft-state correction",
                    "state": state,
                    "isDraft": is_draft,
                }
            }
        }
    }
    _install_raw_response(monkeypatch, json.dumps(payload).encode("utf-8"))

    result = await read_pull_requests([PR_URL])

    assert result.records[PR_URL].status == expected_status, (
        "Terminal lifecycle states must take precedence over the draft flag."
    )
    assert result.is_partial is False, (
        "A complete PR response must remain complete after normalization."
    )


def test_invalid_pr_url_selection_raises_protocol_error() -> None:
    """An invalid URL cannot become a GraphQL selection."""
    with pytest.raises(ProtocolError, match="Invalid GitHub PR URL"):
        pr_field(0, "https://example.invalid/pull/1")


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (TimeoutError(), "deadline"),
        (ProtocolError("invalid"), "protocol"),
        (msgspec.DecodeError("invalid"), "protocol"),
        (OSError("missing"), "cli"),
        (GitHubAppAuthError("auth"), "auth"),
        (GitHubNotInstalledError("missing"), "not_installed"),
        (GitHubRateLimitError("limited"), "rate_limited"),
        (GitHubHTTPError("down", status_code=502), "http"),
    ],
)
def test_failure_category_maps_bounded_diagnostics(
    error: Exception, category: str
) -> None:
    """Each failure class maps to one fixed diagnostic category."""
    assert failure_category(error) == category, (
        "Each failure class must map to its fixed diagnostic category."
    )


@pytest.mark.asyncio
async def test_lookup_reuses_defaults_discovered_between_batches(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A default discovered in one batch is reused by later batches in the call."""
    log_path = tmp_path / "queries.jsonl"
    payloads = [
        {
            "data": {
                **{
                    f"p{index}": {
                        "defaultBranchRef": {"name": "main"} if index == 0 else None,
                        "pullRequest": {
                            "title": f"PR {index + 1}",
                            "state": "OPEN",
                            "isDraft": False,
                        },
                    }
                    for index in range(40)
                }
            }
        },
        {
            "data": {
                "p0": {
                    "pullRequest": {
                        "title": "PR 41",
                        "state": "OPEN",
                        "isDraft": False,
                    }
                }
            }
        },
    ]
    log_path = install_scripted_queries(tmp_path, monkeypatch, payloads)
    urls = [
        f"https://github.com/example/project/pull/{index + 1}" for index in range(41)
    ]

    result = await read_pull_requests(urls, default_branches=DefaultBranchCache())

    queries = log_path.read_text(encoding="utf-8").splitlines()
    assert_default_branch_query_cache(queries)
    assert result.records[urls[40]].default_branch_name == "main", (
        "A later batch must receive the earlier batch's default branch."
    )


@pytest.mark.asyncio
async def test_oversized_github_response_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response over the byte bound raises before decoding."""
    _install_raw_response(monkeypatch, b"x" * (MAX_GITHUB_BYTES + 1))

    await _rejected_batch_lookup(ProtocolError, match="exceeds its bound")


@pytest.mark.asyncio
async def test_malformed_github_json_becomes_a_partial_lookup(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed JSON is reported as unavailable, never an unhandled error."""
    _install_raw_response(monkeypatch, b"not json")

    await _rejected_batch_lookup(msgspec.DecodeError)
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.github_app_transport",
                (
                    "operation=github_transport command_class=graphql "
                    "deadline_class=45s "
                    "outcome=protocol elapsed_ms=<bounded>"
                ),
            ),
            (
                "ishiban.github_app_transport",
                (
                    "operation=github_transport command_class=graphql "
                    "deadline_class=45s "
                    "outcome=protocol elapsed_ms=<bounded>"
                ),
            ),
            ("ishiban.github_pr", "GitHub PR lookup unavailable category=protocol"),
        ],
    )


@pytest.mark.asyncio
async def test_partial_valid_lookup_logs_one_incomplete_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A usable partial result logs one incomplete category, not an error."""
    payload = {"data": {"p0": {"pullRequest": None}}}
    _install_raw_response(monkeypatch, json.dumps(payload).encode("utf-8"))

    result = await read_pull_requests([PR_URL])

    assert result.is_partial is True, "An inaccessible PR must stay partial."
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.github_app_transport",
                (
                    "operation=github_transport command_class=graphql "
                    "deadline_class=45s "
                    "outcome=partial elapsed_ms=<bounded>"
                ),
            ),
            ("ishiban.github_pr", "GitHub PR lookup incomplete category=partial"),
        ],
    )


@pytest.mark.asyncio
async def test_read_pull_requests_uses_an_injected_transport() -> None:
    """The adapter can run through an injected transport without a gh binary."""
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    async def transport(
        urls: list[str], *, known_defaults: dict[str, str] | None = None
    ) -> tuple[GitHubResult, int]:
        """Capture one query and return an empty GraphQL result.

        Returns
        -------
        tuple of GitHubResult and int
            Empty data and a successful exit status.
        """
        await asyncio.sleep(0)
        calls.append((urls, known_defaults))
        return GitHubResult(data={}), 0

    lookup = await read_pull_requests([PR_URL], transport=transport)

    assert calls == [([PR_URL], {})], (
        "The injected transport must receive the validated batch."
    )
    assert lookup.is_partial is True, (
        "An empty result keeps the explicit partial marker."
    )
