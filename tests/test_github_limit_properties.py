"""Check rate-limit decisions independently of envelope shape and batch order."""

import itertools
from unittest import mock

import httpx2
import pytest
from github_lookup_support import scripted_batches
from hypothesis import example, given
from hypothesis import strategies as st

from ishiban.github_app_batch import BatchDeadline, read_by_installation
from ishiban.github_app_config import GitHubRateLimitError
from ishiban.github_app_http import GitHubResult, is_rate_limit_response
from ishiban.github_app_limits import has_rate_limit_error
from ishiban.github_pr import read_pull_requests


@pytest.mark.asyncio
@given(
    script=st.lists(
        st.sampled_from(["success", "ordinary", "refused", "partial"]),
        min_size=1,
        max_size=5,
    ),
    final_size=st.integers(1, 40),
)
@example(script=["success", "ordinary", "partial", "success"], final_size=1)
@example(script=["ordinary", "refused", "success"], final_size=40)
async def test_a_refusal_cuts_off_the_remaining_batches(
    script: list[str], final_size: int
) -> None:
    """An earlier timeout must not hide the first refusal or change its position."""
    count = (len(script) - 1) * 40 + final_size
    urls = [f"https://github.com/example/project/pull/{n + 1}" for n in range(count)]
    transport = scripted_batches(script)
    result = await read_pull_requests(urls, transport=transport)
    expected = []
    for index, signal in enumerate(script):
        if signal in {"success", "partial"}:
            expected.append(urls[index * 40])
        if signal in {"refused", "partial"}:
            assert result.failure == "rate_limited", "A limit supersedes a timeout."
            assert result.is_partial, "A refused lookup is incomplete."
            assert transport.await_count == index + 1, "Stop at the first refusal."
            break
    else:
        assert transport.await_count == len(script), "Only a refusal stops later calls."
    assert list(result.records) == expected, (
        "Keep every usable alias through the refusal."
    )


@given(
    kind=st.sampled_from(["RATE_LIMITED", "RATE_LIMIT", "FORBIDDEN", None]),
    phrase=st.sampled_from(["SECONDARY rate LiMit", "quota", "access denied"]),
    location=st.sampled_from(["top", "errors", "data"]),
    title=st.text(max_size=40),
)
@example(kind=None, phrase="quota", location="data", title="secondary rate limit")
def test_only_error_fields_can_report_a_limit(
    kind: str | None, phrase: str, location: str, title: str
) -> None:
    """Ignore repository content even if it includes a rate-limit message."""
    message = {"message": phrase, "type": kind}
    data = {"title": title + " secondary rate limit", "other": message}
    envelopes = {
        "top": {"data": data, **message},
        "errors": {"data": data, "errors": [{}, message]},
        "data": {"data": data},
    }
    explicit = kind in {"RATE_LIMITED", "RATE_LIMIT"} or phrase.startswith("SECONDARY")
    expected = location != "data" and explicit
    assert has_rate_limit_error(envelopes[location]) is expected, (
        "Inspect error fields only."
    )


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        (429, {}, True),
        (403, {}, True),
        (403, {"Retry-After": "60"}, True),
        (403, {"X-RateLimit-Remaining": "0"}, True),
        (401, {}, False),
    ],
)
def test_http_classification_needs_no_stream(
    status: int, headers: dict[str, str], *, expected: bool
) -> None:
    """The pure decision uses only status, headers and an optional envelope."""
    payload = None if headers else {"message": "Secondary rate limit"}
    assert (
        is_rate_limit_response(status, httpx2.Headers(headers), payload) is expected
    ), "A secondary refusal applies to a forbidden response."


def _group_reply(index: int, kind: str) -> GitHubResult | Exception:
    """Build the installation reply for one generated outcome.

    Returns
    -------
    GitHubResult or Exception
        For example, a partial refusal keeps this installation's alias.
    """
    if kind == "failed":
        return TimeoutError("deadline")
    if kind == "refused":
        return GitHubRateLimitError("refused")
    reason = "rate_limited" if kind == "partial" else None
    return GitHubResult(data={f"p{index}": None}, partial_failure=reason)


@pytest.mark.asyncio
@given(
    outcomes=st.lists(
        st.sampled_from(["success", "failed", "partial", "refused"]),
        min_size=1,
        max_size=10,
    )
)
async def test_no_group_starts_after_a_refusal(outcomes: list[str]) -> None:
    """Observe the first limit across arbitrary mixtures of failures and successes."""
    # A successful first group ensures the adapter returns its partial result
    # even when all following groups fail.
    script = ["success", *outcomes]
    replies = list(itertools.starmap(_group_reply, enumerate(script)))
    stop = next(
        (i for i, kind in enumerate(script) if kind in {"refused", "partial"}), None
    )
    prefix = script if stop is None else script[: stop + 1]
    expected = [
        f"p{i}" for i, kind in enumerate(prefix) if kind in {"success", "partial"}
    ]
    read_group = mock.AsyncMock(side_effect=replies)
    result, _ = await read_by_installation(
        [f"https://github.com/owner{n}/project/pull/1" for n in range(len(script))],
        resolve_installation_id=mock.AsyncMock(side_effect=range(len(script))),
        read_group=read_group,
        deadline=BatchDeadline(10, lambda: 0),
    )
    assert list(result.data or {}) == expected, (
        "Keep all aliases through the first refusal."
    )
    if stop is None:
        assert read_group.await_count == len(script), (
            "Ordinary failures do not stop siblings."
        )
    else:
        assert read_group.await_count == stop + 1, (
            "The refused group must be the last call."
        )
        assert result.partial_failure == "rate_limited", "Keep the reason for stopping."
