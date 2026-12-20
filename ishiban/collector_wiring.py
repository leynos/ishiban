"""Configuration and state-directory ownership for the collector.

``source_ports`` selects the supplied ``CollectorOptions.source_ports`` or
constructs the default pair from ``ishiban.lody_source.LodySource``.
``CollectorResources`` allocates one process budget and background tracker.
``CollectorReaders`` binds auxiliary readers to those resources. Injecting
source ports excludes the optional Lody background reader.

For example, ``CollectorOptions(github=False)`` omits GitHub enrichment, and
``collector_lock`` excludes a second collector from one state directory.
"""

import asyncio
import contextlib
import dataclasses as dc
import fcntl
import functools
import typing as typ

from ishiban.activity_enrichment import (
    COLLECTOR_LODY_CONCURRENCY,
    CollectorEnricher,
    make_lody_semaphore,
)
from ishiban.background_state import BackgroundTaskTracker
from ishiban.enrichment_readers import ExecutorOwnedReaderPorts, provider_only_readers
from ishiban.live_background_probe import LiveBackgroundSweeper, SweepRouting
from ishiban.lody_source import LodySource
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_reads import ProviderReaders, SessionReads, scoped_provider_reads
from ishiban.session_registry import LEGACY_PROVIDER, belongs_to_legacy
from ishiban.stale_active_reconciler import StaleActiveOptions, StaleActiveReconciler
from ishiban.storage.background_sources import stored_background_sources
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.session_queries import native_publisher, session_queries

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.background_schedule_policy import ScheduleScan
    from ishiban.background_state import BackgroundTaskLookup
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.enrichment_readers import EnrichmentReaderPorts
    from ishiban.github_pr import GitHubTransport
    from ishiban.observation import SourcePorts
    from ishiban.source_supervision import AdditionalSource
    from ishiban.stale_active_reconciler import TargetedReader
    from ishiban.storage import Store

    type StaleActiveReaderFactory = cabc.Callable[[], TargetedReader]


class LiveSweeperFactory(typ.Protocol):
    """Build a collector sweep with the same routing and budget as enrichment."""

    def __call__(
        self,
        workspace: str,
        executable: str,
        tracker: BackgroundTaskTracker,
        *,
        routing: SweepRouting,
    ) -> LiveBackgroundSweeper:
        """Bind the routing policy before the collector starts its tasks."""
        ...


class BackgroundReader(typ.Protocol):
    """Bounded automation and schedule read injected into one collector."""

    async def __call__(
        self,
        workspace: str,
        executable: str,
        *,
        schedule_scan: ScheduleScan | None,
        known_session_ids: frozenset[str] | None,
    ) -> BackgroundTaskLookup:
        """Return per-source facts and availability for one catalogue refresh."""
        ...


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ObserverPolicy:
    """Bind source labels and eligible auxiliary tasks at composition."""

    label: typ.Literal["Lody", "Source"]
    exit_message: str
    has_targeted_reads: bool
    repair_stale_activity: bool
    readers: EnrichmentReaderPorts


type BackgroundLoader = cabc.Callable[
    [], cabc.Awaitable[list[tuple[str, frozenset[str]]]]
]


@dc.dataclass(frozen=True, slots=True)
class CollectorOptions:
    """Configure one collector's optional collaborators and cache ownership.

    For example, ``CollectorOptions(github=False)`` omits GitHub enrichment,
    while an injected ``default_branches`` cache is shared with the caller.

    Catalogue refresh always runs after readiness. Set ``auxiliary_tasks=False``
    to disable the native sweep, stale-active repair and activity enrichment
    loops together. With the default source all three are eligible. Injected
    ``source_ports`` never start Lody loops or use its background reader.
    Registered provider readers can run native sweeps and activity
    enrichment without Lody. Stale-active repair remains Lody-only.

    Examples
    --------
    >>> CollectorOptions(github=False).github
    False
    """

    executable: str = "lody"
    github: bool = True
    default_branches: DefaultBranchCache | None = None
    github_transport: GitHubTransport | None = None
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] | None = None
    live_sweep_sleep: cabc.Callable[[float], cabc.Awaitable[None]] | None = None
    background_tracker: BackgroundTaskTracker | None = None
    background_reader: BackgroundReader | None = None
    background_loader: BackgroundLoader | None = None
    live_sweeper_factory: LiveSweeperFactory | None = None
    # Injected like ``live_sweeper_factory`` so tests exercise the real
    # reconciler lifecycle without patching the collector's worker method.
    stale_active_reader_factory: StaleActiveReaderFactory | None = None
    stale_active_clock: cabc.Callable[[], float] | None = None
    provider_readers: ProviderReaders = dc.field(default_factory=dict)
    source_ports: SourcePorts | None = None
    additional_sources: tuple[AdditionalSource, ...] = ()
    read_budget: asyncio.Semaphore | None = None
    auxiliary_tasks: bool = True

    def __post_init__(self) -> None:
        """Reject conflicting modes before constructing any auxiliary readers.

        Raises
        ------
        ValueError
            For example, explicit source ports cannot use a Lody background
            reader override.
        """
        if self.source_ports is not None and self.background_reader is not None:
            message = "source_ports and background_reader are mutually exclusive."
            raise ValueError(message)

    @property
    def observer_policy(self) -> ObserverPolicy:
        """Select fixed labels and read capabilities for this adapter."""
        if self.source_ports is not None:
            return ObserverPolicy(
                label="Source",
                exit_message="Observer exited.",
                has_targeted_reads=self.auxiliary_tasks and bool(self.sweep_readers),
                repair_stale_activity=False,
                readers=provider_only_readers(),
            )
        return ObserverPolicy(
            label="Lody",
            exit_message=(
                "Observer exited; historical gaps cannot be replayed upstream."
            ),
            has_targeted_reads=self.auxiliary_tasks,
            repair_stale_activity=True,
            readers=ExecutorOwnedReaderPorts(),
        )

    @property
    def sweep_readers(self) -> ProviderReaders:
        """Omit readers owned and cancelled by independently attached observers."""
        supervised = {source.instance for source in self.additional_sources}
        return {
            key: ports
            for key, ports in self.provider_readers.items()
            if key[0] not in supervised
        }


def source_ports(options: CollectorOptions, workspace: str) -> SourcePorts:
    """Select explicit read ports or bind the existing Lody configuration.

    Returns
    -------
    SourcePorts
        For example, a test can supply both ports without starting a child.
    """
    if options.source_ports is not None:
        return options.source_ports
    return LodySource(workspace, options.executable).ports()


class _SourceAdmission(asyncio.BoundedSemaphore):
    """Enter a source's reserved share before joining the global read queue."""

    def __init__(self, capacity: int, shared: asyncio.Semaphore) -> None:
        """Use one permit lifetime for both limits, including shielded loads."""
        super().__init__(capacity)
        self._shared = shared

    async def acquire(self) -> typ.Literal[True]:
        """Return local capacity if a deadline interrupts the shared wait.

        Returns
        -------
        bool
            True once both permits belong to the caller.
        """
        await super().acquire()
        try:
            await self._shared.acquire()
        except BaseException:
            super().release()
            raise
        return True

    def release(self) -> None:
        """Return both slots together after the final reader has stopped."""
        super().release()
        self._shared.release()


def _targeted_instances(options: CollectorOptions) -> tuple[str, ...]:
    """Count attached and retained readers that can use targeted slots.

    Returns
    -------
    tuple of str
        For example, a catalogue-only source needs no reserved capacity.
    """
    instances = {} if options.source_ports is not None else {LEGACY_PROVIDER: None}
    attached = {
        item.instance: item.upstream_workspace for item in options.additional_sources
    }
    for (instance, workspace), ports in options.provider_readers.items():
        if (
            instance == LEGACY_PROVIDER
            or attached.get(instance, workspace) != workspace
        ):
            continue
        if any(
            read is not None
            for read in (ports.activity, ports.recency, ports.background)
        ):
            instances[instance] = None
    return tuple(instances)


def _source_budgets(
    options: CollectorOptions, shared: asyncio.Semaphore
) -> dict[str, asyncio.Semaphore]:
    """Reserve a fair share without making an individual reader queue globally.

    Returns
    -------
    dict of str to asyncio.Semaphore
        For example, two observers each reserve two of four slots. More
        retained owners than slots each admit one request to the shared queue.
    """
    instances = _targeted_instances(options)
    if len(instances) <= 1:
        return dict.fromkeys(instances, shared)
    quota, extra = divmod(COLLECTOR_LODY_CONCURRENCY, len(instances))
    return {
        instance: _SourceAdmission(max(1, quota + int(index < extra)), shared)
        for index, instance in enumerate(instances)
    }


class CollectorResources:
    """Own the process budget and background state for one collector."""

    def __init__(
        self,
        workspace: str,
        selected: CollectorOptions,
        default_background: BackgroundReader,
    ) -> None:
        """Allocate once per collector, even when two collectors reuse options."""
        shared = selected.read_budget or make_lody_semaphore()
        self.source_budgets = _source_budgets(selected, shared)
        self.lody_semaphore = self.source_budgets.get(LEGACY_PROVIDER, shared)
        self.background_tasks = selected.background_tracker or BackgroundTaskTracker()
        # All sources share publication fences. Only the default composition
        # supplies the background reader that enables auxiliary worker tasks.
        self.read_background = (
            functools.partial(
                selected.background_reader or default_background,
                workspace,
                selected.executable,
            )
            if selected.source_ports is None
            else None
        )


class CollectorReaders:
    """Bind the auxiliary readers to a collector's existing resources."""

    def __init__(
        self,
        store: Store,
        workspace: str,
        selected: CollectorOptions,
        resources: CollectorResources,
    ) -> None:
        """Share the process budget and catalogue revision across enrichment."""

        async def load_background() -> list[tuple[str, frozenset[str]]]:
            """Decode retained evidence without probing the upstream provider.

            Returns
            -------
            list
                For example, a saved schedule survives an injected catalogue.
            """
            return stored_background_sources(await storage_call(store.snapshot()))

        self.load_background = selected.background_loader or load_background
        providers = dict(selected.sweep_readers)
        self.read_scope = functools.partial(scoped_provider_reads, providers)
        owner_reads = SessionReads(
            session_queries(store),
            providers,
            events=READ_EVENTS,
            semaphore=resources.lody_semaphore,
            source_budgets=resources.source_budgets,
        )

        async def owns_native(session_id: str) -> bool:
            """Restrict CLI probes to the source with the default reader.

            Returns
            -------
            bool
                False for injected sources, even with retained legacy rows.
            """
            return resources.read_background is not None and await belongs_to_legacy(
                owner_reads.queries.owner, owner_reads.queries.workspace_id, session_id
            )

        sweeper_factory = selected.live_sweeper_factory or LiveBackgroundSweeper
        self.live_background = sweeper_factory(
            workspace=workspace,
            executable=selected.executable,
            tracker=resources.background_tasks,
            routing=SweepRouting(
                owner_reads=owner_reads,
                owns_session=owns_native,
                publish_native=native_publisher(store),
            ),
        )
        stale_options = StaleActiveOptions(
            executable=selected.executable,
            publication_scope=self.live_background.publication_scope,
            reader_factory=selected.stale_active_reader_factory,
            semaphore=resources.lody_semaphore,
        )
        if selected.stale_active_clock is not None:
            stale_options = dc.replace(
                stale_options, clock_monotonic=selected.stale_active_clock
            )
        self.stale_active = StaleActiveReconciler(store, workspace, stale_options)
        self.activity_enrichment = CollectorEnricher(
            store,
            workspace,
            selected.executable,
            semaphore=resources.lody_semaphore,
            owner_reads=owner_reads,
            has_legacy_activity=resources.read_background is not None,
        )


@contextlib.contextmanager
def collector_lock(directory: pathlib.Path) -> cabc.Iterator[None]:
    """Exclude a second collector; for example, lock the shared state directory.

    Yields
    ------
    None
        Exclusive ownership of the collector state directory.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "collector.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
