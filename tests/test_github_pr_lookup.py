"""Exercise the bounded GitHub PR lookup adapter and its failure boundaries."""

import datetime as dt
import json
import sys
import typing as typ

import msgspec
import pytest
from test_pull_requests import PR_URL, enable_fake_gh, fake_gh

from ishiban.domain import PullRequest
from ishiban.github_pr import (
    MAX_GITHUB_BYTES,
    _failure_category,
    _read_pr_batch,
    to_domain_stack_facts,
)
from ishiban.github_query import pr_field
from ishiban.lody import GitHubStackFacts, read_pull_requests
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_nonzero_gh_exit_preserves_valid_partial_graphql_data(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The full query is well formed and partial GraphQL data stays useful."""
    expected_query = (
        'query {p0:repository(owner:"example",name:"project")'
        "{defaultBranchRef{name} pullRequest(number:1){title state isDraft "
        "baseRefName headRefName isCrossRepository mergedAt}}}"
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
    source = "\n".join([
        f"#!{sys.executable}",
        "import json",
        "import sys",
        f"assert json.load(sys.stdin) == {{'query': {expected_query!r}}}",
        f"print({json.dumps(payload)!r})",
        "raise SystemExit(1)",
        "",
    ])
    executable = fake_gh(tmp_path, source)
    enable_fake_gh(monkeypatch, executable.parent)

    result = await read_pull_requests([PR_URL])

    assert result.records[PR_URL] == PullRequest(
        url=PR_URL,
        status="open",
        title="Plan: retain this record",
        base_ref_name="prerequisite-branch",
        default_branch_name="main",
    ), "A nonzero CLI exit must preserve usable typed GraphQL records."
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
    tmp_path: pathlib.Path,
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
    source = "\n".join([
        f"#!{sys.executable}",
        "import sys",
        "sys.stdin.read()",
        f"print({json.dumps(payload)!r})",
        "",
    ])
    executable = fake_gh(tmp_path, source)
    enable_fake_gh(monkeypatch, executable.parent)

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
    ],
)
def test_failure_category_maps_bounded_diagnostics(
    error: Exception, category: str
) -> None:
    """Each failure class maps to one fixed diagnostic category."""
    assert _failure_category(error) == category, (
        "Each failure class must map to its fixed diagnostic category."
    )


@pytest.mark.asyncio
async def test_oversized_github_response_is_rejected(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response over the byte bound raises before decoding."""
    source = "\n".join([
        f"#!{sys.executable}",
        "import sys",
        "sys.stdin.read()",
        f"print('x' * {MAX_GITHUB_BYTES + 1})",
        "",
    ])
    executable = fake_gh(tmp_path, source)
    enable_fake_gh(monkeypatch, executable.parent)

    with pytest.raises(ProtocolError, match="exceeds its bound"):
        await _read_pr_batch([PR_URL])

    result = await read_pull_requests([PR_URL])

    assert result.is_partial is True, (
        "A bounded-response failure must become a partial lookup."
    )
    assert result.records == {}, "Rejected output must not fabricate PR facts."


@pytest.mark.asyncio
async def test_malformed_github_json_becomes_a_partial_lookup(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed JSON is reported as unavailable, never an unhandled error."""
    source = "\n".join([
        f"#!{sys.executable}",
        "import sys",
        "sys.stdin.read()",
        "print('not json')",
        "",
    ])
    executable = fake_gh(tmp_path, source)
    enable_fake_gh(monkeypatch, executable.parent)

    with pytest.raises(msgspec.DecodeError):
        await _read_pr_batch([PR_URL])

    result = await read_pull_requests([PR_URL])

    assert result.is_partial is True, "Undecodable output must become a partial lookup."
    assert result.records == {}, "Malformed output must not fabricate PR facts."
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.github_pr"
    ]
    assert warnings == ["GitHub PR lookup unavailable category=protocol"], (
        "A decode failure must emit exactly one bounded protocol warning."
    )


@pytest.mark.asyncio
async def test_partial_valid_lookup_logs_one_incomplete_warning(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A usable partial result logs one incomplete category, not an error."""
    payload = {"data": {"p0": {"pullRequest": None}}}
    source = "\n".join([
        f"#!{sys.executable}",
        "import sys",
        "sys.stdin.read()",
        f"print({json.dumps(payload)!r})",
        "",
    ])
    executable = fake_gh(tmp_path, source)
    enable_fake_gh(monkeypatch, executable.parent)

    result = await read_pull_requests([PR_URL])

    assert result.is_partial is True, "An inaccessible PR must stay partial."
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.github_pr"
    ]
    assert warnings == ["GitHub PR lookup incomplete category=partial"], (
        "A partial lookup must emit exactly one bounded partial warning."
    )
