"""Drive one attached observer under its captured source and generation.

Each accepted ready event is journalled before the first auxiliary task starts.
The task lifetime encloses stream teardown so a late transport failure retains
the last refusal, and all children finish before the caller closes its reads.
"""

import asyncio
import contextlib
import dataclasses as dc
import functools
import typing as typ

from ishiban.collector_health import SourceHealth
from ishiban.collector_retry import ingest_with_retry
from ishiban.observation import SourceDiagnostic
from ishiban.observer_diagnostics import (
    ObserverErrorRecorder,
    ObserverKind,
    StoreHealth,
    map_source_failure,
)
from ishiban.storage.journal_writer import journal_envelope
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation import Observation, SessionObservation
    from ishiban.source_supervision import SourceScope

GENERATION_ERRORS = (OSError, TimeoutError, ValueError)
type StartTasks = cabc.Callable[[SourceHealth], list[asyncio.Task[None]]]


@contextlib.asynccontextmanager
async def _auxiliary_tasks(
    start: StartTasks, health: SourceHealth
) -> cabc.AsyncIterator[cabc.Callable[[], None]]:
    """Own all children started by the first acknowledged ready event.

    Yields
    ------
    Callable
        A readiness callback that ignores repeated ready events.
    """
    tasks: list[asyncio.Task[None]] | None = None

    def ready() -> None:
        """Start one refresh and any configured enrichment tasks."""
        nonlocal tasks
        if tasks is None:
            health.state = "catalogue_ready"
            tasks = start(health)

    try:
        yield ready
    finally:
        if tasks is not None:
            await cancel_and_reap(tasks)


@dc.dataclass(frozen=True, slots=True)
class ObserverGeneration:
    """Pin all ingestion, readiness and diagnostics to one attachment.

    ``on_rate_limit`` runs before the diagnostic is stored, so a slow health
    write cannot delay the pause of optional reads.
    """

    scope: SourceScope
    generation: int
    kind: ObserverKind
    on_rate_limit: cabc.Callable[[], None] | None = None

    async def follow(self, observe: SessionObservation, start: StartTasks) -> None:
        """Drive the stream until EOF or failure, preserving teardown order.

        For example, a clean EOF without refusal raises a protocol error
        with the adapter's message.
        """
        recorder = ObserverErrorRecorder(
            StoreHealth(self.scope.lifecycle, self.generation),
            self.generation,
            log_suffix=self.scope.refresh.reports.sink.log_suffix,
        )
        health = SourceHealth(state="connecting")

        async with _auxiliary_tasks(start, health) as ready:
            try:
                await self._observe(observe, recorder, health, ready)
            except GENERATION_ERRORS as error:
                self._raise_failure(error, recorder)
            else:
                raise recorder.exit_error(self.kind)

    async def _observe(
        self,
        observe: SessionObservation,
        recorder: ObserverErrorRecorder,
        health: SourceHealth,
        ready: cabc.Callable[[], None],
    ) -> None:
        """Keep diagnostics separate from journal events in source order."""
        async with observe(self.scope.workspace_id) as records:
            async for record in records:
                if isinstance(record, SourceDiagnostic):
                    if record.is_rate_limited and self.on_rate_limit is not None:
                        self.on_rate_limit()
                    await recorder.record_summary(
                        record.summary, state=health.report().state
                    )
                    continue
                await self._ingest(record, ready)

    async def _ingest(
        self, record: Observation, ready: cabc.Callable[[], None]
    ) -> None:
        """Retry the same opaque evidence and signal readiness only after commit."""
        write = functools.partial(
            self.scope.lifecycle.ingest,
            journal_envelope(record.event),
            self.generation,
            raw=record.provenance,
        )
        await ingest_with_retry(write, self.scope.settings.sleep)
        if record.event.type == "ready":
            ready()

    def _raise_failure(
        self, error: Exception, recorder: ObserverErrorRecorder
    ) -> typ.Never:
        """Preserve cancellation and classify one sanitized stream failure.

        Raises
        ------
        CancelledError
            When the adapter masks pending cancellation during teardown.
        """
        if self.scope.cancellation_pending():
            raise asyncio.CancelledError from None
        failure, category = map_source_failure(error, recorder.last_summary)
        recorder.log_source_failure(category)
        raise failure from error
