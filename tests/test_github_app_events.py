"""Verify the bounded rate-limit and token-retry records of the App client."""

import asyncio
import contextlib
import logging
import typing as typ
from unittest import mock

import httpx2
import pytest
from diagnostic_assertions import is_allowed_warning
from hypothesis import given
from hypothesis import strategies as st
from test_github_pr_support import make_mock_app_client, make_mock_app_reader

from ishiban import github_app_diagnostics
from ishiban.github_app_config import GitHubAppError
from ishiban.github_app_diagnostics import MAX_LOGGED_COUNT, log_rate_limit

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER_NAME = "ishiban.github_app_transport"
SECRETS = ("ghs_mock", "private detail", "example", "/graphql")


def _checked_records(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Return the client's records after checking that each one is redacted.

    Returns
    -------
    list[tuple[int, str]]
        Each record's level and message.
    """
    records = [record for record in caplog.records if record.name == LOGGER_NAME]
    for record in records:
        message = record.getMessage()
        assert record.exc_info is None, "Records cannot carry a traceback."
        assert not any(secret in message for secret in SECRETS), (
            "Keep records redacted."
        )
        assert record.levelno < logging.WARNING or is_allowed_warning(
            record.name, message
        ), "Every warning must be in the ADR 0011 allowlist."
    return [(record.levelno, record.getMessage()) for record in records]


async def _query(
    caplog: pytest.LogCaptureFixture,
    replies: cabc.Iterable[httpx2.Response | BaseException],
) -> tuple[BaseException | None, list[tuple[int, str]]]:
    """Send one query whose attempts receive ``replies`` in order.

    Returns
    -------
    tuple[BaseException or None, list[tuple[int, str]]]
        The failure, if any, then each record's level and message.
    """
    pending = iter(replies)

    def answer(_request: httpx2.Request) -> httpx2.Response:
        """Return or raise the next scripted reply.

        Returns
        -------
        httpx2.Response
            The scripted response.
        """
        reply = next(pending)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    client = make_mock_app_client(("example",), answer)
    failure: BaseException | None = None
    try:
        with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
            await client.execute_graphql("example", "query { viewer }")
    except (GitHubAppError, TimeoutError, asyncio.CancelledError) as error:
        failure = error
    finally:
        await client.close()
    assert next(pending, None) is None, "Send exactly the scripted attempts."
    return failure, _checked_records(caplog)


@pytest.mark.parametrize(
    ("second", "outcome", "level"),
    [
        (httpx2.Response(200, json={"data": {}}), "ok", logging.DEBUG),
        (httpx2.Response(401), "auth", logging.WARNING),
        (httpx2.Response(502), "http", logging.WARNING),
        (httpx2.ReadTimeout("private detail"), "deadline", logging.WARNING),
        (asyncio.CancelledError("private detail"), "cancelled", logging.INFO),
    ],
    ids=["ok", "auth", "http", "deadline", "cancelled"],
)
@pytest.mark.asyncio
async def test_token_retry_records_the_second_outcome(
    caplog: pytest.LogCaptureFixture,
    second: httpx2.Response | BaseException,
    outcome: str,
    level: int,
) -> None:
    """A rejected token leaves one record of how the retry ended."""
    failure, records = await _query(caplog, [httpx2.Response(401), second])
    assert (failure is None) == (outcome == "ok"), "The retry outcome must propagate."
    assert records == [
        (
            level,
            f"operation=github_transport event=token_retry attempt=2 outcome={outcome}",
        )
    ], "Record the retry once, with its fixed outcome."


@pytest.mark.asyncio
async def test_an_accepted_token_records_no_retry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ordinary path stays silent at this boundary."""
    failure, records = await _query(caplog, [httpx2.Response(200, json={"data": {}})])
    assert (failure, records) == (None, []), "Only a second attempt is a retry."


@pytest.mark.parametrize(
    ("headers", "wait", "remaining"),
    [
        ({"retry-after": "60", "x-ratelimit-remaining": "0"}, "60", "0"),
        ({}, "unknown", "unknown"),
        ({"retry-after": "Wed, 23 Dec 2026 10:00:00 GMT"}, "unknown", "unknown"),
        ({"retry-after": "9" * 30}, "999999", "unknown"),
    ],
    ids=["both", "neither", "date", "huge"],
)
@pytest.mark.asyncio
async def test_rate_limit_records_the_wait_and_quota(
    caplog: pytest.LogCaptureFixture,
    headers: dict[str, str],
    wait: str,
    remaining: str,
) -> None:
    """A refusal shows how long to wait without quoting GitHub's text."""
    failure, records = await _query(caplog, [httpx2.Response(429, headers=headers)])
    assert isinstance(failure, GitHubAppError), "The refusal must propagate."
    assert failure.category == "rate_limited", "Keep the fixed failure category."
    assert records == [
        (
            logging.WARNING,
            (
                "operation=github_transport event=rate_limited "
                f"retry_after_seconds={wait} remaining={remaining}"
            ),
        )
    ], "Record each refusal once with bounded integers."


@pytest.mark.parametrize("data", [{}, {"p0": {"pullRequest": None}}])
@pytest.mark.asyncio
async def test_spent_graphql_quota_is_recorded_with_or_without_data(
    caplog: pytest.LogCaptureFixture, data: dict[str, object]
) -> None:
    """GitHub reports a spent GraphQL quota inside a successful response."""
    reader = make_mock_app_reader(
        lambda _: httpx2.Response(
            200,
            headers={"X-RateLimit-Remaining": "0"},
            json={"data": data, "errors": [{"message": "private detail"}]},
        )
    )
    with (
        caplog.at_level(logging.DEBUG, logger=LOGGER_NAME),
        contextlib.nullcontext() if data else pytest.raises(GitHubAppError),
    ):
        await reader(["https://github.com/example/project/pull/1"])
    records = _checked_records(caplog)
    assert [row for row in records if "event=rate_limited" in row[1]] == [
        (
            logging.WARNING,
            (
                "operation=github_transport event=rate_limited "
                "retry_after_seconds=unknown remaining=0"
            ),
        )
    ], "Record the spent quota once."


_COUNTS = st.none() | st.integers(min_value=0)


@given(wait=_COUNTS, remaining=_COUNTS)
def test_every_rate_limit_record_stays_in_the_allowlist(
    wait: int | None, remaining: int | None
) -> None:
    """No header value can produce a record outside the fixed shape."""
    with mock.patch.object(github_app_diagnostics, "LOGGER") as logger:
        log_rate_limit(retry_after_seconds=wait, remaining=remaining)
    logger.warning.assert_called_once()
    (message,) = logger.warning.call_args.args
    assert is_allowed_warning(LOGGER_NAME, message), "Bound every header value."
    if wait is not None and wait <= MAX_LOGGED_COUNT:
        assert f"retry_after_seconds={wait} " in message, "Keep an ordinary wait."
