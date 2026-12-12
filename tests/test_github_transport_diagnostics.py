"""Verify bounded, redacted GitHub App GraphQL timing on both client paths."""

import asyncio
import logging
import re
import typing as typ

import httpx2
import pytest
from test_github_pr_support import (
    TEST_RSA_KEY,
    install_mock_github_app,
    make_github_app_mock_transport,
    make_installation_payload,
)
from test_pull_requests import PR_URL

from ishiban import github_app_transport
from ishiban.github_app_config import GitHubAppConfig
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.github_pr import read_pull_requests
from ishiban.github_transport import GitHubResult, read_github_result

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_ELAPSED_MS = 60_000
TIMING = re.compile(
    r"operation=github_transport command_class=graphql deadline_class=45s "
    r"outcome=(?P<outcome>ok|partial|deadline|protocol|cli|auth|"
    r"not_installed|rate_limited|http|error|cancelled) "
    r"elapsed_ms=(?P<elapsed>0|[1-9][0-9]{0,4})\Z"
)
_COMPLETE: dict[str, object] = {
    "data": {
        "p0": {
            "pullRequest": {"title": "Safe title", "state": "OPEN", "isDraft": False}
        }
    }
}


def _response_handler(
    payload: dict[str, object],
) -> cabc.Callable[[httpx2.Request], httpx2.Response]:
    """Supply static GraphQL data through an in-process HTTP handler.

    Returns
    -------
    collections.abc.Callable
        A handler for one synthetic GraphQL payload.
    """

    def handle(_request: httpx2.Request) -> httpx2.Response:
        """Return the fixed GraphQL JSON payload.

        Returns
        -------
        httpx2.Response
            Synthetic HTTP 200 response.
        """
        return httpx2.Response(200, json=payload)

    return handle


async def _read_batch(
    monkeypatch: pytest.MonkeyPatch,
    handler: cabc.Callable[[httpx2.Request], httpx2.Response],
    *,
    is_shared: bool,
) -> tuple[GitHubResult, int]:
    """Use either the standalone wrapper or a reused App transport.

    Returns
    -------
    tuple[GitHubResult, int]
        Decoded response and transport partial code.
    """
    if not is_shared:
        install_mock_github_app(monkeypatch, handler, owners=("example",))
        return await read_github_result([PR_URL])
    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            (make_installation_payload(101, "example"),), api_handler=handler
        ),
    )
    try:
        return await transport.read_pr_batch([PR_URL])
    finally:
        await transport.close()


def _assert_one_timing(
    caplog: pytest.LogCaptureFixture, *, outcome: str, level: int
) -> None:
    """Require one capped timing with no URL, token, payload or traceback."""
    records = [
        record
        for record in caplog.records
        if record.name == "ishiban.github_app_transport"
    ]
    assert len(records) == 1, "One GraphQL batch needs one timing record."
    assert records[0].levelno == level, "Outcome severity must be fixed."
    diagnostic = records[0].getMessage()
    matched = TIMING.fullmatch(diagnostic)
    assert matched is not None, "Timing contains only allowed fixed fields."
    assert matched["outcome"] == outcome, "The batch outcome must be explicit."
    assert int(matched["elapsed"]) <= MAX_ELAPSED_MS, (
        "Elapsed time must stay within the diagnostic cap."
    )
    assert PR_URL not in diagnostic, "PR identity cannot enter timing."
    assert "ghs_mock" not in diagnostic, "App tokens cannot enter timing."
    assert "private detail" not in diagnostic, "Exception text cannot enter timing."
    assert records[0].exc_info is None, "Timing cannot carry a traceback."


@pytest.mark.parametrize("is_shared", [False, True], ids=["standalone", "shared"])
@pytest.mark.asyncio
async def test_complete_app_batch_has_one_quiet_timing(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    is_shared: bool,
) -> None:
    """Complete GraphQL data emits DEBUG timing on both transport paths."""
    with caplog.at_level(logging.DEBUG, logger="ishiban.github_app_transport"):
        result, code = await _read_batch(
            monkeypatch, _response_handler(_COMPLETE), is_shared=is_shared
        )
    assert code == 0, "The complete response remains successful."
    assert result.data is not None, "The decoder must retain GraphQL data."
    assert result.data.get("p0") is not None, "The requested alias must remain."
    _assert_one_timing(caplog, outcome="ok", level=logging.DEBUG)


@pytest.mark.parametrize("is_shared", [False, True], ids=["standalone", "shared"])
@pytest.mark.parametrize(
    "payload",
    [
        {"data": None},
        {"data": {}},
        {"data": {"p0": {"pullRequest": None}}},
        {"data": {}, "errors": [{}]},
    ],
    ids=["missing-data", "missing-alias", "missing-pr", "graphql-errors"],
)
@pytest.mark.asyncio
async def test_incomplete_app_batch_has_operator_visible_timing(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    payload: dict[str, object],
    *,
    is_shared: bool,
) -> None:
    """Missing data, aliases, PRs and GraphQL errors remain partial."""
    with caplog.at_level(logging.DEBUG, logger="ishiban.github_app_transport"):
        result, code = await _read_batch(
            monkeypatch, _response_handler(payload), is_shared=is_shared
        )
    assert code == 0, "A decoded HTTP 200 retains its transport code."
    assert isinstance(result.data, dict), "The decoder must return typed data."
    _assert_one_timing(caplog, outcome="partial", level=logging.WARNING)


@pytest.mark.parametrize("is_shared", [False, True], ids=["standalone", "shared"])
@pytest.mark.asyncio
async def test_app_timeout_records_warning_without_private_error(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    is_shared: bool,
) -> None:
    """An HTTP timeout propagates with one redacted warning."""

    def timeout(_request: httpx2.Request) -> httpx2.Response:
        """Simulate a request deadline at the in-process HTTP boundary.

        Raises
        ------
        httpx2.ReadTimeout
            The synthetic request has exceeded its deadline.
        """
        message = "private detail"
        raise httpx2.ReadTimeout(message)

    with (
        caplog.at_level(logging.DEBUG, logger="ishiban.github_app_transport"),
        pytest.raises(TimeoutError),
    ):
        await _read_batch(monkeypatch, timeout, is_shared=is_shared)
    _assert_one_timing(caplog, outcome="deadline", level=logging.WARNING)


@pytest.mark.parametrize("is_shared", [False, True], ids=["standalone", "shared"])
@pytest.mark.asyncio
async def test_unexpected_app_error_propagates_with_warning_timing(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    is_shared: bool,
) -> None:
    """An unexpected error is neither cached nor silently classified as success."""

    def fail(_request: httpx2.Request) -> httpx2.Response:
        """Raise an unexpected private exception at the synthetic HTTP edge.

        Raises
        ------
        ValueError
            The synthetic transport failed unexpectedly.
        """
        message = "private detail"
        raise ValueError(message)

    with (
        caplog.at_level(logging.DEBUG, logger="ishiban.github_app_transport"),
        pytest.raises(ValueError, match="private detail"),
    ):
        await _read_batch(monkeypatch, fail, is_shared=is_shared)
    _assert_one_timing(caplog, outcome="error", level=logging.WARNING)


@pytest.mark.asyncio
async def test_partial_lookup_keeps_transport_and_lookup_warnings_distinct(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One valid but absent PR preserves both transport and lookup diagnostics."""
    install_mock_github_app(
        monkeypatch,
        _response_handler({"data": {"p0": {"pullRequest": None}}}),
        owners=("example",),
    )
    with caplog.at_level(logging.WARNING):
        lookup = await read_pull_requests([PR_URL])
    assert lookup.is_partial, "A missing PR remains partial to the caller."
    _assert_one_timing(caplog, outcome="partial", level=logging.WARNING)
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.github_pr"
    ]
    assert warnings == ["GitHub PR lookup incomplete category=partial"], (
        "The lookup boundary keeps its own fixed partial warning."
    )


@pytest.mark.parametrize("is_shared", [False, True], ids=["standalone", "shared"])
@pytest.mark.asyncio
async def test_cancelled_app_batch_has_info_timing_and_propagates(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    is_shared: bool,
) -> None:
    """Cancellation is informational control flow, not a warning."""

    def cancel(_request: httpx2.Request) -> httpx2.Response:
        """Cancel one synthetic in-flight GraphQL request.

        Raises
        ------
        asyncio.CancelledError
            The synthetic request was cancelled.
        """
        raise asyncio.CancelledError

    with (
        caplog.at_level(logging.DEBUG, logger="ishiban.github_app_transport"),
        pytest.raises(asyncio.CancelledError),
    ):
        await _read_batch(monkeypatch, cancel, is_shared=is_shared)
    _assert_one_timing(caplog, outcome="cancelled", level=logging.INFO)


@pytest.mark.asyncio
async def test_total_deadline_retains_first_installation_when_second_stalls(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A later stalled installation cannot erase an earlier valid PR."""
    second_started = asyncio.Event()
    never = asyncio.Event()
    delegate = make_github_app_mock_transport(
        (
            make_installation_payload(101, "example"),
            make_installation_payload(102, "leynos"),
        ),
        api_handler=_response_handler(_COMPLETE),
    )

    class StalledSecondGroup(httpx2.AsyncBaseTransport):
        """Delay only the second GraphQL group after normal App authorization."""

        async def handle_async_request(
            self, request: httpx2.Request
        ) -> httpx2.Response:
            """Serve App requests, or wait for cancellation on the second group.

            Returns
            -------
            httpx2.Response
                Synthetic App or GraphQL response.
            """
            if request.url.path == "/graphql" and b"leynos" in request.content:
                second_started.set()
                await never.wait()
            return await delegate.handle_async_request(request)

        async def aclose(self) -> None:
            """Close the in-process delegate transport."""
            await delegate.aclose()

    monkeypatch.setattr(github_app_transport, "TOTAL_TIMEOUT_SECONDS", 0.2)
    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=StalledSecondGroup(),
    )
    try:
        with caplog.at_level(logging.DEBUG, logger="ishiban.github_app_transport"):
            response, code = await asyncio.wait_for(
                transport.read_pr_batch([
                    PR_URL,
                    "https://github.com/leynos/other/pull/2",
                ]),
                timeout=1,
            )
    finally:
        await transport.close()
    assert second_started.is_set(), "The second group must reach its stall."
    assert code == 1, "The total deadline makes the batch partial."
    assert response.data is not None, "The first group supplied valid data."
    assert response.data.get("p0") is not None, "The first PR survives the stall."
    _assert_one_timing(caplog, outcome="partial", level=logging.WARNING)
