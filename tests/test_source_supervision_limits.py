"""Check source identity isolation, cooperative deadlines and refusal recovery."""

import asyncio
import contextlib
import typing as typ
from unittest import mock

import pytest
from diagnostic_assertions import drain
from falcon import testing
from storage_support import opened_store, rejected_source
from test_source_supervision import _event, _Pacing, _Source, _start, _wait

from ishiban import diagnostics, observation, source_supervision
from ishiban.api import EventsResource, create_app
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_retry import SourceHealth
from ishiban.observation_journal import SupersededGenerationError
from ishiban.source_supervision import AdditionalSource
from ishiban.storage.journal_writer import journal_envelope
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path


@pytest.mark.asyncio
async def test_wrong_upstream_workspace_retires_only_the_invalid_worker(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A conflicting restart preserves the stored binding and sibling progress."""
    primary, invalid = _Source("w1"), _Source("wrong")
    async with opened_store(tmp_path) as store:
        original = store.journal("local", upstream_workspace="remote")
        generation = await original.begin_generation()
        await original.health("following", generation)
    async with opened_store(tmp_path) as store:
        original = store.journal("local", upstream_workspace="remote")
        task = _start(store, primary, invalid, _Pacing())
        try:
            disabled = await _wait(store, "following", "disabled")
            assert disabled["providerInstance"] == "local", (
                "Retire only the conflicting instance."
            )
            assert "workspace" in str(disabled["lastError"]), (
                "Explain the identity conflict."
            )
            async with asyncio.timeout(5):
                await primary.queue.put(_event("w1", 2))
                await primary.accepted.wait()
            assert await store.journal("lody-default").checkpoint("stream") == 2, (
                "Continue to commit the healthy sibling's stream."
            )
            assert not task.done(), "Keep supervising the healthy observer."
            assert invalid.attempts == 0, "Never attach to the conflicting workspace."
            with pytest.raises(SupersededGenerationError):
                await original.health("following", generation)
            assert await original.current_generation() is None, (
                "Disable provider sweeps."
            )
            assert await original.begin_generation() == generation + 2, (
                "Keep the binding."
            )
        finally:
            await cancel_and_reap([task])
        drain()
        tag = diagnostics.identity_tag("local")
        assert (
            f"operation=source.refresh category=disabled provider_tag={tag}"
            in caplog.messages
        ), "Identify the disabled source without logging its raw name."
        assert primary.closed == 1, "Reap the surviving observer at shutdown."


@pytest.mark.asyncio
async def test_stalled_sources_release_capacity_to_a_waiting_refresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two stalled catalogue readers cannot prevent the next source progressing."""
    monkeypatch.setattr(source_supervision, "REFRESH_TIMEOUT_SECONDS", 0.4)
    primary = _Source("w1")
    stalled = [_Source(name, gate=asyncio.Event()) for name in ("a", "b")]
    async with opened_store(tmp_path) as store:
        collector = Collector(
            store,
            "selector",
            options=CollectorOptions(github=False, source_ports=primary.ports()),
        )
        collector.generation = await store.begin_generation()
        tasks = []
        try:
            async with asyncio.timeout(2):
                for source in stalled:
                    peer = collector.scope._worker(
                        collector,
                        AdditionalSource(
                            source.workspace, source.workspace, source.ports
                        ),
                    )
                    peer.generation = await peer.scope.lifecycle.begin_generation()
                    tasks.append(asyncio.create_task(peer._refresh_once()))
                await asyncio.gather(*(item.entered.wait() for item in stalled))
                await collector._refresh_once()
                await asyncio.gather(*tasks)
            assert peer.scope.outcome_counts()["source.refresh.timeout"] == 1, (
                "Count each expired refresh."
            )
            drain()
            for name in ("a", "b"):
                tag = diagnostics.identity_tag(name)
                warning = (
                    f"operation=source.refresh category=timeout provider_tag={tag}"
                )
                assert warning in caplog.messages, "Report each timed-out source."
            assert primary.entered.is_set(), "Admit the queued refresh."
            assert await store.session_projection("child"), "Publish healthy rows."
        finally:
            await cancel_and_reap(tasks)


@pytest.mark.asyncio
async def test_refusal_poll_deadline_survives_immediate_reconnects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Simulate a cancelled wait at 60 and 180 seconds, then the next due poll."""
    sleep = mock.AsyncMock(side_effect=asyncio.CancelledError)
    source = _Source("w1")
    async with opened_store(tmp_path) as store:
        collector = Collector(
            store,
            "selector",
            options=CollectorOptions(
                github=False, source_ports=source.ports(), sleep=sleep
            ),
        )
        for now in (0, 60, 180, 300):
            source.entered.clear()
            monkeypatch.setattr(
                source_supervision, "monotonic", mock.Mock(return_value=now)
            )
            collector.generation = await store.begin_generation()
            try:
                await collector._refresh_once(health=SourceHealth.blocked_by("refused"))
            except asyncio.CancelledError:
                sleep.assert_awaited_with(300 - now)
            assert source.entered.is_set() == (now in {0, 300}), (
                "Preserve the poll cadence."
            )
        assert collector.scope.outcome_counts()["source.refresh.deferred"] == 2, (
            "Count both waits."
        )
        drain()
        tag = diagnostics.identity_tag(collector.scope.instance)
        summaries = [line for line in caplog.messages if "category=deferrals" in line]
        assert summaries == [
            f"operation=source.refresh category=deferrals provider_tag={tag} total=2"
        ], "Summarize both deferrals once when polling resumes."


@pytest.mark.asyncio
async def test_refusal_pauses_targeted_reads_while_sibling_keeps_observing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive real observation, refusal, quiet polling and ready recovery together."""
    primary, peer, pacing = _Source("w1"), _Source("remote"), _Pacing()
    probes: list[int] = []
    stopped = asyncio.Event()

    async def probe(generation: cabc.Callable[[], int], **_options: object) -> None:
        """Represent a long-running targeted read owned by one generation."""
        probes.append(generation())
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async with opened_store(tmp_path) as store:
        worker = Collector(
            store,
            "selector",
            options=CollectorOptions(
                github=False,
                sleep=pacing.sleep,
                background_reader=mock.AsyncMock(return_value=None),
                additional_sources=(
                    AdditionalSource("local", peer.workspace, peer.ports),
                ),
            ),
        )
        worker.ports = primary.ports()
        monkeypatch.setattr(worker.activity_enrichment, "run_forever", probe)
        task = asyncio.create_task(worker.run())
        try:
            await _wait(store, "following", "following")
            primary.queue.put_nowait(observation.SourceDiagnostic("refused"))
            primary.queue.put_nowait(None)
            await _wait(store, "disconnected", "following")
            assert stopped.is_set(), "Reap the targeted read on refusal."
            peer.queue.put_nowait(_event("remote", 2))
            await asyncio.wait_for(peer.accepted.wait(), timeout=2)
            assert probes == [1], "Keep targeted reads paused while refused."
            pacing.reconnect.set()
            await _wait(store, "following", "following")
            assert probes == [1, 2], "Resume exactly once after the next ready."
            assert peer.attempts == 1, "Keep the sibling attached."
        finally:
            await cancel_and_reap([task])


@pytest.mark.asyncio
async def test_repeated_mismatch_has_one_public_disabled_event(tmp_path: Path) -> None:
    """A repeated mismatch preserves the checkpoint and publishes one safe phase."""
    async with opened_store(tmp_path) as store:
        original = store.journal("private-node", upstream_workspace="remote")
        generation = await original.begin_generation()
        await original.ingest(journal_envelope(_event("remote", 1).event), generation)
        await original.health("following", generation)
        cursor = await store.current_cursor()
        invalid = store.journal("private-node", upstream_workspace="wrong")
        for _ in range(2):
            with rejected_source("foreign_workspace"):
                await invalid.begin_generation()
        # The disabled generation is visible in health. It cannot authorize
        # ingestion, even for an already committed stream position.
        with rejected_source("disabled_source"):
            await original.ingest(
                journal_envelope(_event("remote", 1).event), generation + 1
            )
        assert len(await store.events(cursor)) == 1, (
            "Do not duplicate the disabled event."
        )
        assert await original.checkpoint("stream") == 1, (
            "Keep the original replay position."
        )
        async with testing.ASGIConductor(create_app(store)) as api:
            snapshot = (await api.simulate_get("/api/v1/snapshot")).json
            async with contextlib.aclosing(
                EventsResource(store).tail(cursor)
            ) as stream:
                frame = await anext(stream)
            assert (
                typ.cast("dict[str, object]", frame.json)["projection"]
                == snapshot["collector"]
            ), "Replay the disabled phase."
            source = snapshot["collector"]["sources"][0]
            assert source["state"] == "disabled", (
                "Do not leave the retired source following."
            )
            assert source["lastError"], "Report a source-specific error."
            assert source["providerInstance"].startswith("source:"), (
                "Publish the public alias."
            )
