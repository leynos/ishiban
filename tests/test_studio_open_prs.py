"""Exercise bounded prerequisite evidence without contacting GitHub."""

import asyncio
import datetime as dt
import json
import typing as typ
from unittest import mock

import pytest

from ishiban.github_app_config import GitHubRateLimitError
from ishiban.github_app_http import GitHubRateLimitSnapshot, GitHubRESTResponse
from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.studio_open_prs import OpenPullRequests

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.studio_responses import StudioResponse

_REPO = "leynos/ishiban"
_START = dt.datetime(2026, 12, 30, tzinfo=dt.UTC)


def _pr(
    number: int, *, head_repo: str = _REPO, draft: bool = False
) -> dict[str, object]:
    """Build one minimal REST PR row, including the head repository.

    Returns
    -------
    dict[str, object]
        Minimal open pull-request node.
    """
    return {
        "number": number,
        "title": f"PR {number}",
        "state": "open",
        "draft": draft,
        "head": {"ref": f"feature/{number}", "repo": {"full_name": head_repo}},
    }


def _response(rows: list[dict[str, object]]) -> GitHubRESTResponse:
    """Keep a provider page within the real transport's response shape.

    Returns
    -------
    GitHubRESTResponse
        A successful bounded REST body.
    """
    return GitHubRESTResponse(
        status_code=200,
        body=json.dumps(rows).encode(),
        etag=None,
        rate_limit=GitHubRateLimitSnapshot(),
    )


def _subject() -> tuple[OpenPullRequests, mock.AsyncMock, list[dt.datetime]]:
    """Return a virtual-clock catalogue and a scripted transport.

    Returns
    -------
    tuple[OpenPullRequests, AsyncMock, list[datetime]]
        Subject, fake bounded read, and mutable clock instant.
    """
    instant = [_START]
    transport = mock.AsyncMock()
    return OpenPullRequests(CacheClock(lambda: instant[0])), transport, instant


async def _read(
    catalogue: OpenPullRequests, transport: mock.AsyncMock, *, refresh: bool
) -> StudioResponse:
    """Bind the test repository and scripted transport for a catalogue read.

    Returns
    -------
    StudioResponse
        The provider result, including cache and refusal evidence.
    """
    return await catalogue.read(
        _REPO, typ.cast("GitHubAppTransport", transport), refresh=refresh
    )


@pytest.mark.asyncio
async def test_open_prs_include_drafts_but_not_fork_heads(
    snapshot: SnapshotAssertion,
) -> None:
    """Only a branch that belongs to the linked repository may be a base."""
    catalogue, transport, _ = _subject()
    transport.get_rest.return_value = _response([
        _pr(12, draft=True),
        _pr(13, head_repo="elsewhere/fork"),
    ])
    answer = await _read(catalogue, transport, refresh=False)
    rows = typ.cast("list[dict[str, object]]", answer.payload["pullRequests"])
    assert [row["number"] for row in rows] == [12], "Keep only the local draft."
    assert rows == snapshot, "Preserve the selector row contract."
    assert answer.payload["isTruncated"] is False, "A short page is complete."


@pytest.mark.asyncio
async def test_open_prs_cache_and_refresh_are_explicit() -> None:
    """A fresh catalogue costs no second provider call until forced or expired."""
    catalogue, transport, instant = _subject()
    transport.get_rest.side_effect = [_response([_pr(12)]), _response([])]
    first = await _read(catalogue, transport, refresh=False)
    second = await _read(catalogue, transport, refresh=False)
    assert first.payload["freshness"] == "refreshed", "The first read contacts GitHub."
    assert second.payload["freshness"] == "cached", "Reuse the fresh page."
    assert transport.get_rest.await_count == 1, "Avoid a second provider call."
    instant[0] += dt.timedelta(minutes=6)
    latest = await _read(catalogue, transport, refresh=False)
    assert latest.payload["pullRequests"] == [], "Remove closed entries on expiry."
    assert transport.get_rest.await_count == 2, "Fetch once after expiry."


@pytest.mark.asyncio
async def test_open_prs_refusal_retains_stale_rows_and_respects_retry_after() -> None:
    """A 429 cannot turn a formerly open PR into a fresh selection or churn."""
    catalogue, transport, instant = _subject()
    transport.get_rest.side_effect = [
        _response([_pr(12)]),
        GitHubRateLimitError("refused", retry_after_seconds=900),
        _response([]),
    ]
    await _read(catalogue, transport, refresh=False)
    refused = await _read(catalogue, transport, refresh=True)
    assert refused.payload["freshness"] == "stale", (
        "A refusal makes retained evidence stale."
    )
    assert refused.payload["errorCategory"] == "rate_limited", (
        "Expose the provider refusal."
    )
    assert len(typ.cast("list[object]", refused.payload["pullRequests"])) == 1, (
        "Preserve the known row."
    )
    instant[0] += dt.timedelta(minutes=14)
    await _read(catalogue, transport, refresh=True)
    assert transport.get_rest.await_count == 2, (
        "Manual refresh must respect Retry-After."
    )
    instant[0] += dt.timedelta(minutes=2)
    recovered = await _read(catalogue, transport, refresh=True)
    assert recovered.payload["freshness"] == "refreshed", "The probe succeeds."
    assert not recovered.payload["pullRequests"], "Discard stale rows."
    assert transport.get_rest.await_count == 3, "Allow one probe after cooldown."


@pytest.mark.asyncio
async def test_invalid_utf8_retains_stale_prs_and_backs_off() -> None:
    """Malformed provider bytes must follow the redacted protocol-failure path."""
    catalogue, transport, _ = _subject()
    malformed = GitHubRESTResponse(
        status_code=200,
        body=b"\xff",
        etag=None,
        rate_limit=GitHubRateLimitSnapshot(),
    )
    transport.get_rest.side_effect = [_response([_pr(12)]), malformed]
    await _read(catalogue, transport, refresh=False)
    failed = await _read(catalogue, transport, refresh=True)
    assert failed.payload["freshness"] == "stale", "Keep the last dated page."
    assert failed.payload["errorCategory"] == "protocol", "Redact bad bytes."
    assert failed.payload["pullRequests"], "Retain last-known entries."
    await _read(catalogue, transport, refresh=True)
    assert transport.get_rest.await_count == 2, "Back off after a bad page."


@pytest.mark.asyncio
async def test_open_prs_cap_and_concurrent_read_share_one_catalogue() -> None:
    """Three full pages mark a partial list while concurrent callers share it."""
    catalogue, transport, _ = _subject()
    transport.get_rest.side_effect = [
        _response([_pr(page * 100 + index) for index in range(1, 101)])
        for page in range(3)
    ]
    first, second = await asyncio.gather(
        _read(catalogue, transport, refresh=False),
        _read(catalogue, transport, refresh=False),
    )
    assert first.payload["isTruncated"] is True, "Flag the page ceiling."
    assert len(typ.cast("list[object]", first.payload["pullRequests"])) == 300, (
        "Keep all three pages."
    )
    assert second.payload["freshness"] == "cached", "Reuse the concurrent read."
    assert transport.get_rest.await_count == 3, "Fetch each page only once."
