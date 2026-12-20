"""Configuration and state-directory ownership for the collector.

``source_ports`` selects the supplied ``CollectorOptions.source_ports`` or
constructs the default pair from ``ishiban.lody_source.LodySource``.
``CollectorResources`` allocates one process budget and background tracker.
``CollectorReaders`` binds auxiliary readers to those resources. Injecting
source ports excludes the optional Lody background reader.

For example, ``CollectorOptions(github=False)`` omits GitHub enrichment, and
``collector_lock`` excludes a second collector from one state directory.
"""

import contextlib
import dataclasses as dc
import fcntl
import functools
import typing as typ

from ishiban.activity_enrichment import CollectorEnricher, make_lody_semaphore
from ishiban.background_state import BackgroundTaskTracker
from ishiban.live_background_probe import LiveBackgroundSweeper, SweepRouting
from ishiban.lody_source import LodySource
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_reads import ProviderReaders, SessionReads
from ishiban.session_registry import belongs_to_legacy
from ishiban.stale_active_reconciler import StaleActiveOptions, StaleActiveReconciler
from ishiban.storage.session_queries import native_publisher, session_queries

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.background_schedule_policy import ScheduleScan
    from ishiban.background_state import BackgroundTaskLookup
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.github_pr import GitHubTransport
    from ishiban.observation import SourcePorts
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
    live_sweeper_factory: LiveSweeperFactory | None = None
    # Injected like ``live_sweeper_factory`` so tests exercise the real
    # reconciler lifecycle without patching the collector's worker method.
    stale_active_reader_factory: StaleActiveReaderFactory | None = None
    stale_active_clock: cabc.Callable[[], float] | None = None
    provider_readers: ProviderReaders = dc.field(default_factory=dict)
    source_ports: SourcePorts | None = None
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


class CollectorResources:
    """Own the process budget and background state for one collector."""

    def __init__(
        self,
        workspace: str,
        selected: CollectorOptions,
        default_background: BackgroundReader,
    ) -> None:
        """Allocate once per collector, even when two collectors reuse options."""
        self.lody_semaphore = make_lody_semaphore()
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
        owner_reads = SessionReads(
            session_queries(store),
            selected.provider_readers,
            events=READ_EVENTS,
            semaphore=resources.lody_semaphore,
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
