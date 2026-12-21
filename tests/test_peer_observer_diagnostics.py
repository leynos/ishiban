"""Verify the peer identity across one supervised observer failure."""

import asyncio
import typing as typ

import pytest
from diagnostic_assertions import assert_warning_contract
from storage_support import opened_store
from test_source_supervision import _Pacing, _Source, _start

from ishiban import diagnostics, observation
from ishiban.collector_retry import CATALOGUE_INTERVAL_SECONDS
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path


class _RefusedPeer(_Source):
    """Deliver a sanitized refusal followed by a private transport error."""

    async def _events(self) -> cabc.AsyncGenerator[observation.SourceDiagnostic]:
        """Fail during the same attachment that reported the refusal.

        Yields
        ------
        observation.SourceDiagnostic
            One bounded headline.

        Raises
        ------
        OSError
            When the collector asks for the next record.
        """
        yield observation.SourceDiagnostic("Lody observer error: rate limited")
        message = "/private/socket"
        raise OSError(message)


class _Reconnect(_Pacing):
    """Expose the jittered wait without sleeping through the retry."""

    def __init__(self) -> None:
        """Capture only reconnects, ignoring the periodic catalogue clock."""
        super().__init__()
        self.delays: asyncio.Queue[float] = asyncio.Queue()

    async def sleep(self, delay: float) -> None:
        """Publish the actual reconnect wait before blocking."""
        if delay != CATALOGUE_INTERVAL_SECONDS:
            self.delays.put_nowait(delay)
        await super().sleep(delay)


@pytest.mark.asyncio
async def test_peer_observer_tags_refusal_and_transport_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Require the same exact peer tag from both recorder and reconnect policy."""
    pacing = _Reconnect()
    with caplog.at_level("WARNING"):
        async with opened_store(tmp_path) as store:
            task = _start(store, _Source("w1"), _RefusedPeer("remote"), pacing)
            try:
                delay = await asyncio.wait_for(pacing.delays.get(), timeout=5)
            finally:
                await cancel_and_reap([task])
    tag = diagnostics.identity_tag("local")
    recorder = "ishiban.observer_diagnostics"
    assert_warning_contract(
        caplog,
        [
            (
                recorder,
                (
                    "Lody observer error: rate limited; still following the observer."
                    f" provider_tag={tag}"
                ),
            ),
            (
                recorder,
                f"Observer source failed. error_class=OSError provider_tag={tag}",
            ),
            (
                "ishiban.observer_backoff",
                (
                    f"Source refused the observer; reconnecting in {int(delay)} s."
                    f" provider_tag={tag}"
                ),
            ),
        ],
        secrets=("local", "remote", "/private/socket"),
    )
