"""Configuration and state-directory ownership for the collector.

For example, ``CollectorOptions(github=False)`` omits GitHub enrichment, and
``collector_lock`` excludes a second collector from one state directory.
"""

import contextlib
import dataclasses as dc
import fcntl
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.background_schedule_policy import ScheduleScan
    from ishiban.background_state import BackgroundTaskLookup, BackgroundTaskTracker
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.github_pr import GitHubTransport
    from ishiban.live_background_probe import LiveBackgroundSweeper
    from ishiban.stale_active_reconciler import TargetedReader

    type StaleActiveReaderFactory = cabc.Callable[[], TargetedReader]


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
    live_sweeper_factory: (
        cabc.Callable[[str, str, BackgroundTaskTracker], LiveBackgroundSweeper] | None
    ) = None
    # Injected like ``live_sweeper_factory`` so tests exercise the real
    # reconciler lifecycle without patching the collector's worker method.
    stale_active_reader_factory: StaleActiveReaderFactory | None = None
    stale_active_clock: cabc.Callable[[], float] | None = None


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
