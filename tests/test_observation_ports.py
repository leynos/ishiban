"""Run one source contract against plain facts and the Lody CLI boundary."""

import asyncio
import contextlib
import dataclasses as dc
import functools
import typing as typ
from unittest import mock

import msgspec
import pytest
from collector_support import collector_for_store
from diagnostic_assertions import assert_warning_contract
from lody_process_support import controlled_observer_lines
from sqlalchemy import event as sql_event
from storage_support import as_snapshot, opened_store
from test_collector_enrichment import _fake_readers
from test_protocol import event_line

from ishiban import lody_source
from ishiban.collector import Collector, CollectorOptions
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.observation import (
    CataloguePage,
    DiscoveredSession,
    LifecycleEvent,
    Observation,
    ProtocolError,
    SourceDiagnostic,
    SourcePorts,
)
from ishiban.observer_backoff import ObserverBackoff
from ishiban.protocol import decode_catalogue
from ishiban.storage.journal_writer import journal_envelope

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.domain import CatalogueEntry
    from ishiban.storage import Store


@dc.dataclass(slots=True)
class MemorySource:
    """Supply trusted facts without any transport, optionally failing mid-stream."""

    page: CataloguePage
    failure: ValueError | OSError | None = None
    closed: asyncio.Event | None = None

    async def discover(self) -> CataloguePage:
        """Return the fixture page.

        Returns
        -------
        CataloguePage
            The exact facts supplied by the scenario.
        """
        self.page.require_workspace(self.page.workspace_id)
        return self.page

    @contextlib.asynccontextmanager
    async def observe(
        self, workspace_id: str
    ) -> cabc.AsyncIterator[cabc.AsyncIterator[Observation | SourceDiagnostic]]:
        """Close the iterator deterministically on cancellation.

        Yields
        ------
        AsyncIterator
            A diagnostic followed by readiness unless validation fails.
        """
        try:
            async with contextlib.aclosing(self._events(workspace_id)) as events:
                yield events
        finally:
            if self.closed is not None:
                self.closed.set()

    async def _events(
        self, workspace_id: str
    ) -> cabc.AsyncGenerator[Observation | SourceDiagnostic]:
        """Hold the active stream open until its owner cancels.

        Yields
        ------
        Observation or SourceDiagnostic
            Ready and diagnostic facts.
        """
        if self.failure is not None:
            raise self.failure
        yield SourceDiagnostic("busy")
        self.page.require_workspace(workspace_id)
        yield Observation(
            LifecycleEvent(
                workspace_id=workspace_id,
                type="ready",
                observed_at=1,
                sequence=1,
                stream_id="stream",
            )
        )
        await asyncio.Event().wait()


@pytest.fixture
def source(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> cabc.Callable[..., SourcePorts]:
    """Build either adapter for the same partial catalogue and lifecycle.

    Returns
    -------
    Callable
        A source constructor with optional malformed Lody input.
    """

    def build(
        *, malformed: bool = False, closed: asyncio.Event | None = None
    ) -> SourcePorts:
        """Keep test transport seams below the application ports.

        Returns
        -------
        SourcePorts
            Both capabilities for the selected source.
        """
        if request.param == "memory":
            fake = MemorySource(
                CataloguePage(
                    workspace_id="w1",
                    sessions=[DiscoveredSession(id="new")],
                    complete=False,
                ),
                closed=closed,
            )
            return SourcePorts(fake, fake.observe)
        page = decode_catalogue(
            b'{"workspaceId":"w1","sessions":[{"id":"new"}],"complete":false,"ok":true}'
        )
        monkeypatch.setattr(
            lody_source, "read_catalogue", mock.AsyncMock(return_value=page)
        )
        stdout = asyncio.StreamReader()
        stdout.feed_data(b'{"type":"error","error":"busy (private)"}\n')
        stdout.feed_data(
            (b"{" if malformed else event_line(private="original", workspaceId="w1"))
            + b"\n"
        )
        monkeypatch.setattr(
            lody_source,
            "observer_lines",
            functools.partial(controlled_observer_lines, stdout=stdout, closed=closed),
        )
        return lody_source.LodySource("selector").ports()

    return build


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["memory", "lody"], indirect=True)
async def test_source_queries_leave_store_health_and_sweeps_unchanged(
    source: cabc.Callable[..., SourcePorts], tmp_path: Path
) -> None:
    """Neither discovery nor attachment may issue SQL, even for a diagnostic."""
    async with opened_store(tmp_path) as store:
        options = CollectorOptions(github=False, source_ports=source())
        collector = Collector.primary(store, "selector", options=options)
        collector.generation = await store.begin_generation()
        before = await store.snapshot()
        sql = mock.Mock()
        engine = store._engine.sync_engine
        sql_event.listen(engine, "before_cursor_execute", sql)
        try:
            page = await collector.ports.catalogue.discover()
            assert not page.complete, "Read the partial page."
            async with collector.ports.observation(store.workspace_id) as events:
                diagnostic = await anext(events)
                assert isinstance(diagnostic, SourceDiagnostic), "Read diagnostics."
                ready = await anext(events)
                assert isinstance(ready, Observation), "Read a lifecycle event."
                assert ready.event.type == "ready", "Attach before testing publication."
        finally:
            sql_event.remove(engine, "before_cursor_execute", sql)
        sql.assert_not_called()
        assert await store.snapshot() == before, "Only reconciliation may publish."
        assert collector.live_background.catalogue_revision == 0, "No native sweep."
        assert collector.stale_active.catalogue_revision == 0, "No stale sweep."


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["memory", "lody"], indirect=True)
async def test_partial_page_preserves_previous_membership(
    source: cabc.Callable[..., SourcePorts], tmp_path: Path
) -> None:
    """A partial page publishes its good rows without refreshing sweep membership."""
    page = await source().catalogue.discover()
    async with opened_store(tmp_path) as store:
        collector = await collector_for_store(store)
        before = await store.snapshot()
        with pytest.raises(ProtocolError, match="different workspace"):
            await collector.reconcile(dc.replace(page, workspace_id="foreign"))
        with pytest.raises(ProtocolError, match="missing or duplicate"):
            await collector.reconcile(dc.replace(page, sessions=page.sessions * 2))
        assert await store.snapshot() == before, "Reject invalid facts before writes."
        await collector.reconcile(
            CataloguePage(workspace_id="w1", sessions=[DiscoveredSession(id="old")])
        )
        previous = collector.stale_active.catalogue_revision
        stale = collector.stale_active
        with mock.patch.object(
            stale, "invalidate_sessions", wraps=stale.invalidate_sessions
        ) as fence:
            await collector.reconcile(page)
        fence.assert_called_once_with(frozenset({"new"}))
        assert await store.session_projection("old"), "Keep omitted sessions."
        assert await store.session_projection("new"), "Publish good rows."
        assert collector.stale_active.catalogue_revision == previous + 1, (
            "Partial publication must fence older reads."
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "workspace", "malformed"),
    [
        ("memory", "foreign", False),
        ("lody", "foreign", False),
        ("lody", "w1", True),
    ],
    indirect=["source"],
)
async def test_reject_invalid_evidence(
    source: cabc.Callable[..., SourcePorts], workspace: str, *, malformed: bool
) -> None:
    """Neither malformed nor foreign input can become a lifecycle event."""
    async with source(malformed=malformed).observation(workspace) as events:
        assert isinstance(await anext(events), SourceDiagnostic), (
            "Diagnostics bypass stream sequence."
        )
        with pytest.raises(ProtocolError, match=r".+"):
            await asyncio.wait_for(anext(events), timeout=0.1)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["memory", "lody"], indirect=True)
async def test_readiness_and_cancellation(
    source: cabc.Callable[..., SourcePorts],
    tmp_path: Path,
) -> None:
    """Cancel a blocked read only after consuming a validated ready event."""
    closed = asyncio.Event()
    ports = source(closed=closed)
    async with ports.observation("w1") as events:
        diagnostic = await anext(events)
        assert isinstance(diagnostic, SourceDiagnostic), (
            "A diagnostic is separate evidence."
        )
        assert "private" not in diagnostic.summary, (
            "Diagnostics stay bounded and sanitized."
        )
        ready = await anext(events)
        assert isinstance(ready, Observation), "Readiness is a lifecycle event."
        assert ready.event.type == "ready", "Do not manufacture a different event."
        assert ready.event.sequence == 1, "The diagnostic consumed no sequence."
        if isinstance(ports.catalogue, MemorySource):
            assert ready.provenance is None, "Memory has no transport evidence."
        else:
            assert ready.provenance is not None, "Keep the original Lody record."
            assert b"original" in ready.provenance, (
                "Retain unknown fields in source evidence."
            )
        async with opened_store(tmp_path) as store:
            journal = store.journal("test")
            generation = await journal.begin_generation()
            event = journal_envelope(ready.event)
            cursor = await journal.ingest(event, generation, raw=ready.provenance)
            assert (
                await journal.ingest(event, generation, raw=ready.provenance) == cursor
            ), "Replay must return a stable receipt."
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(events), timeout=0.1)
    assert closed.is_set(), "Release the underlying attachment before returning."
    async with opened_store(tmp_path) as store:
        journal = store.journal("test")
        assert await journal.checkpoint("stream") == 1, "Restore committed readiness."
        assert await store.current_cursor() == cursor, "Replay must not append a row."


async def _seed_family(store: Store) -> tuple[Collector, CataloguePage]:
    """Seed a family whose child can later advance its message time.

    Returns
    -------
    tuple[Collector, CataloguePage]
        A ready collector and the complete page it published.
    """
    root = DiscoveredSession(id="root")
    child = DiscoveredSession(id="child", parent_session_id="root", last_message_at=1)
    page = CataloguePage(workspace_id="w1", sessions=[root, child])
    worker = Collector.primary(store, "selector", CollectorOptions(github=False))
    worker.generation = await store.begin_generation()
    await worker.reconcile(page)
    return worker, page


async def _assert_recency(worker: Collector, store: Store) -> None:
    """Verify the committed timestamp through the guarded family recency write."""
    await worker.activity_enrichment.enrich_once(
        worker.generation, readers=InjectedReaderPorts(*_fake_readers([]))
    )
    row = await store.session_projection("child")
    assert row is not None, "Keep the child projection."
    assert row.get("recencyChecked") is True, (
        "Keep the omitted parent and use the new child timestamp for selection."
    )


@pytest.mark.asyncio
async def test_partial_page_refreshes_known_enrichment_times(tmp_path: Path) -> None:
    """Partial discovery updates an existing member without replacing its family."""
    async with opened_store(tmp_path) as store:
        collector, page = await _seed_family(store)
        _, child = page.sessions
        await collector.reconcile(
            dc.replace(
                page, complete=False, sessions=[dc.replace(child, last_message_at=2)]
            )
        )
        await _assert_recency(collector, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [False, True], ids=["partial", "complete"])
async def test_failed_page_retains_committed_recency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, complete: bool
) -> None:
    """Retry an unrelated page after committing only the first changed member."""
    async with opened_store(tmp_path) as store:
        worker, page = await _seed_family(store)
        root, child = page.sessions
        write = store.catalogue

        async def fail_second(entry: CatalogueEntry, generation: int) -> int | None:
            """Simulate failure after the first row has reached the journal.

            Returns
            -------
            int or None
                Cursor for a committed child, if changed.

            Raises
            ------
            OSError
                When the second row reaches storage.
            """
            if entry.session_id == "root":
                message = "Row unavailable."
                raise OSError(message)
            return await write(entry, generation)

        interrupted = dc.replace(
            page,
            complete=complete,
            sessions=[dc.replace(child, last_message_at=2), root],
        )
        with monkeypatch.context() as patch:
            patch.setattr(store, "catalogue", fail_second)
            with pytest.raises(OSError, match="Row unavailable"):
                await worker.reconcile(interrupted)
        await worker.reconcile(dc.replace(page, complete=False, sessions=[root]))
        await _assert_recency(worker, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [OSError, TimeoutError, msgspec.DecodeError])
async def test_source_failure_keeps_private_detail_out_of_health(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: type[OSError | ValueError]
) -> None:
    """An iterator failure before its first diagnostic must not disclose host paths."""
    source = MemorySource(
        CataloguePage(workspace_id="w1", sessions=[]),
        failure=kind("/private/source.sock"),
    )
    ports = SourcePorts(source, source.observe)
    async with opened_store(tmp_path) as store:
        worker = Collector.primary(
            store, "selector", options=CollectorOptions(source_ports=ports)
        )
        worker.generation = await store.begin_generation()
        await worker._observe_generation(None, ObserverBackoff())
        health = as_snapshot(await store.snapshot())["collector"]
        assert health["lastError"] == (
            f"Observer unavailable ({kind.__name__}); reconnecting."
        ), "Expose the exception category only."
        warning = f"Observer source failed. error_class={kind.__name__}"
        assert_warning_contract(
            caplog, [("ishiban.observer_diagnostics", warning)], secrets=["private"]
        )
