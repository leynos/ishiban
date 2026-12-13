"""Probe GitHub App origin, deadline, and response-buffer contracts offline."""

import asyncio
import typing as typ

import httpx2
import pytest
from test_github_pr_support import (
    TEST_RSA_KEY,
    make_github_app_mock_transport,
    make_installation_payload,
)

from ishiban import github_app_http, github_app_transport
from ishiban.github_app_config import GitHubAppConfig
from ishiban.github_app_http import read_bounded_body
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_INSTALLATIONS = (make_installation_payload(10, "leynos"),)


async def _assert_operation_deadline(
    task: asyncio.Task[typ.Any], transport: GitHubAppTransport, operation: str
) -> None:
    """Require a stalled operation to time out and release its transport."""
    try:
        await asyncio.sleep(0.09)
        assert task.done(), f"{operation} must stop after the total deadline."
        with pytest.raises(TimeoutError):
            await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await transport.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "https://outside.invalid/private",
        "http://outside.invalid/private",
        "//outside.invalid/private",
    ],
)
async def test_rest_rejects_external_or_network_paths_before_authorization(
    path: str,
) -> None:
    """An untrusted REST path cannot carry the installation token off origin."""
    attempted: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        """Record only mocked requests, including any attempted external host.

        Returns
        -------
        httpx2.Response
            Empty successful fixture response.
        """
        attempted.append((str(request.url), request.headers.get("authorization", "")))
        return httpx2.Response(200, json={})

    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            _INSTALLATIONS, api_handler=handler
        ),
    )
    try:
        with pytest.raises((ValueError, ProtocolError)):
            await transport.get_rest("leynos", path)
        assert not attempted, "Rejected paths must not send an installation token."
        accepted = await transport.get_rest("leynos", "/repos/leynos/ishiban")
        assert accepted.status_code == 200, "A local API path must remain usable."
        assert attempted[0][0].startswith("https://api.github.com/repos/"), (
            "Accepted REST paths must stay on the configured API origin."
        )
    finally:
        await transport.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["graphql", "rest"])
async def test_operation_deadline_includes_installation_semaphore_wait(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """A saturated per-installation limiter cannot extend the total deadline."""
    monkeypatch.setattr(github_app_transport, "TOTAL_TIMEOUT_SECONDS", 0.025)
    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(_INSTALLATIONS),
    )
    semaphore = transport._semaphore_for(10)
    await transport.list_installations()
    await semaphore.acquire()
    await semaphore.acquire()
    task: asyncio.Task[object] | None = None
    try:
        request = (
            transport.execute_graphql("leynos", "query { viewer { login } }")
            if operation == "graphql"
            else transport.get_rest("leynos", "/repos/leynos/ishiban")
        )
        task = asyncio.create_task(request)
        await asyncio.sleep(0.09)
        assert task.done(), "The operation deadline must end a semaphore wait."
        with pytest.raises(TimeoutError):
            await task
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        semaphore.release()
        semaphore.release()
        await transport.close()


@pytest.mark.asyncio
async def test_installation_discovery_has_a_total_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stalled App-JWT discovery read must respect the outer operation bound."""
    monkeypatch.setattr(github_app_transport, "TOTAL_TIMEOUT_SECONDS", 0.025)
    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(_INSTALLATIONS),
    )

    async def stalled_auth(_method: str, _path: str) -> bytes:
        """Hold the mocked discovery read until its owning task is cancelled.

        Returns
        -------
        bytes
            No bytes: the deadline must cancel this fixture first.
        """
        await asyncio.Event().wait()
        return b"[]"

    monkeypatch.setattr(transport._tokens, "_request_auth_bytes", stalled_auth)
    task = asyncio.create_task(transport.list_installations())
    await _assert_operation_deadline(task, transport, "Discovery")


@pytest.mark.asyncio
async def test_graphql_deadline_cancels_a_stalled_response_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response that emits one chunk then stops cannot outlive its deadline."""
    monkeypatch.setattr(github_app_transport, "TOTAL_TIMEOUT_SECONDS", 0.025)

    class StalledStream(httpx2.AsyncByteStream):
        """Yield a partial JSON body before waiting indefinitely."""

        async def __aiter__(self) -> cabc.AsyncIterator[bytes]:
            """Yield a partial body and hold the rest until cancellation.

            Yields
            ------
            bytes
                Incomplete GraphQL JSON prefix.
            """
            yield b'{"data":'
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            """Allow the cancelled response context to release its stream."""

    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            _INSTALLATIONS,
            api_handler=lambda _request: httpx2.Response(200, stream=StalledStream()),
        ),
    )
    task = asyncio.create_task(
        transport.execute_graphql("leynos", "query { viewer { login } }")
    )
    await _assert_operation_deadline(task, transport, "The stalled body read")


@pytest.mark.asyncio
async def test_decoded_chunk_is_rejected_before_buffer_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A large decoded block cannot enter the accumulated response buffer."""
    limit = 64

    class GuardedBuffer(bytearray):
        """Fail if the bounded reader attempts to append beyond its limit."""

        def extend(self, block: cabc.Iterable[typ.SupportsIndex]) -> None:
            """Reject an oversized append before the base buffer grows."""
            block_bytes = bytes(block)
            assert len(self) + len(block_bytes) <= limit, (
                "The response buffer must never exceed its configured bound."
            )
            super().extend(block_bytes)

    monkeypatch.setattr(github_app_http, "bytearray", GuardedBuffer, raising=False)
    with pytest.raises(ProtocolError):
        await read_bounded_body(
            httpx2.Response(200, content=b"x" * (limit + 1)), limit=limit
        )
