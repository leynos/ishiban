"""Adapt injected and owned Lody readers to explicit enrichment evidence ports.

Collector enrichment passes each activity and show read a public execution
watermark, private enrichment fence and, for show reads, message evidence. This
module makes reader ownership explicit in its types: ``InjectedReaderPorts``
supplies both evidence readers for one call, ``OwnedReaderPorts`` reuses a
caller-owned ``LazyActivity``/``SessionShowReader`` pair, and
``ExecutorOwnedReaderPorts`` requests a pair whose lifecycle belongs to the
enrichment scope.

``resolve_sweep_readers`` turns an injected or caller-owned source into
``SweepReaders`` without creating or closing readers.
``opened_reader_ports`` materializes an executor-owned pair through
``create_owned_readers`` and closes only that pair through
``closing_readers``. ``close_readers`` and ``closing_readers`` share one
``contextlib.AsyncExitStack`` teardown so a failing first close never skips the
second. These adapters perform no logging, storage writes or policy decisions.
"""

import contextlib
import dataclasses as dc
import functools
import typing as typ

from ishiban.lazy_activity import LazyActivity
from ishiban.session_show import (
    SessionShowMetadata,
    SessionShowReader,
    ShowReadEvidence,
)

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban import domain, task_ownership

type ActivityReader = cabc.Callable[
    [str, int, int | None], cabc.Awaitable[domain.ObservedSession | None]
]
type ShowReader = cabc.Callable[
    [str, int, ShowReadEvidence], cabc.Awaitable[SessionShowMetadata | None]
]
type ActivityReadPort = ActivityReader
type ShowReadPort = ShowReader
type OwnedReaders = tuple[LazyActivity, SessionShowReader]


@dc.dataclass(frozen=True, slots=True)
class InjectedReaderPorts:
    """Both evidence readers injected by a caller for one sweep or loop."""

    activity: ActivityReader
    show: ShowReader
    idle_status: domain.IdleStatusReader | None = None


@dc.dataclass(frozen=True, slots=True)
class OwnedReaderPorts:
    """A caller-owned reader pair whose lifecycle stays with the caller."""

    readers: OwnedReaders
    idle_status: domain.IdleStatusReader | None = None
    group: task_ownership.ReadGroup | None = None


@dc.dataclass(frozen=True, slots=True)
class ExecutorOwnedReaderPorts:
    """Request a reader pair created and closed by the enrichment scope."""

    idle_status: domain.IdleStatusReader | None = None


type SweepReaderSource = InjectedReaderPorts | OwnedReaderPorts
type EnrichmentReaderPorts = SweepReaderSource | ExecutorOwnedReaderPorts


@dc.dataclass(frozen=True, slots=True)
class SweepReaders:
    """Resolved evidence-bearing ports for one collector enrichment sweep."""

    activity: ActivityReadPort
    show: ShowReadPort
    idle_status: domain.IdleStatusReader


def create_owned_readers(
    workspace_id: str,
    workspace: str,
    executable: str,
    *,
    semaphore: asyncio.Semaphore | None = None,
) -> OwnedReaders:
    """Build one bounded reader pair sharing the supplied Lody semaphore.

    Returns
    -------
    OwnedReaders
        Activity and session-show readers for one generation or sweep lifetime.
    """
    # A persisted ``unknown`` is a final answer, so the poll must see it rather
    # than mistake it for a failed read and ask again.
    activity = LazyActivity.with_unknown_persisted(
        workspace_id, workspace, executable, semaphore=semaphore
    )
    show = SessionShowReader(
        workspace_id,
        workspace,
        executable,
        semaphore=semaphore,
    )
    return activity, show


async def close_readers(readers: OwnedReaders) -> None:
    """Close every owned reader, continuing past a failing close."""
    async with contextlib.AsyncExitStack() as stack:
        for reader in readers:
            stack.push_async_callback(reader.close)


@contextlib.asynccontextmanager
async def closing_readers(readers: OwnedReaders) -> cabc.AsyncIterator[None]:
    """Close every owned reader, continuing past a failing close.

    Yields
    ------
    None
        Control while both readers remain open for the scoped lifetime.
    """
    try:
        yield
    finally:
        await close_readers(readers)


@contextlib.asynccontextmanager
async def opened_reader_ports(
    ports: EnrichmentReaderPorts,
    *,
    create_owned: cabc.Callable[[], OwnedReaders],
    group: task_ownership.ReadGroup | None = None,
) -> cabc.AsyncIterator[SweepReaderSource]:
    """Resolve executor-owned ports and close only the pair it creates.

    Yields
    ------
    SweepReaderSource
        Injected or caller-owned ports unchanged, or an executor-created pair
        wrapped as ``OwnedReaderPorts`` until the scope exits.
    """
    if not isinstance(ports, ExecutorOwnedReaderPorts):
        yield ports
        return
    owned = create_owned()
    async with closing_readers(owned):
        yield OwnedReaderPorts(owned, idle_status=ports.idle_status, group=group)


def resolve_sweep_readers(
    ports: SweepReaderSource,
    *,
    default_idle_status: domain.IdleStatusReader,
) -> SweepReaders:
    """Resolve an explicit reader source without creating or closing readers.

    Returns
    -------
    SweepReaders
        Evidence-bearing activity and show ports plus the selected idle reader.
    """
    idle_status = ports.idle_status or default_idle_status
    if isinstance(ports, InjectedReaderPorts):
        return SweepReaders(ports.activity, ports.show, idle_status)
    activity, show = ports.readers
    activity_read = activity.read
    show_read = show.read
    if ports.group is not None:
        activity_read = functools.partial(activity_read, group=ports.group)
        show_read = functools.partial(show_read, group=ports.group)
    return SweepReaders(
        _owned_evidence_port(activity_read, "catalogue_revision"),
        _owned_evidence_port(show_read, "evidence"),
        idle_status,
    )


def _owned_evidence_port[Evidence, Result](
    read: cabc.Callable[
        [str, int],
        cabc.Awaitable[Result],
    ],
    evidence_key: str,
) -> cabc.Callable[[str, int, Evidence], cabc.Awaitable[Result]]:
    """Bind one owned reader method to its keyword-only evidence port.

    The keyword is fixed by the owned reader contract: ``catalogue_revision``
    for activity reads and ``evidence`` for show reads.

    Returns
    -------
    Callable[[str, int, Evidence], Awaitable[Result]]
        Adapter that forwards ``evidence`` under ``evidence_key`` unchanged.
    """

    async def read_port(session_id: str, basis: int, evidence: Evidence) -> Result:
        """Read through the owned reader with the captured evidence.

        Returns
        -------
        Result
            The owned reader's verified or unavailable result.
        """
        return await typ.cast("cabc.Callable[..., cabc.Awaitable[Result]]", read)(
            session_id, basis, **{evidence_key: evidence}
        )

    return read_port


def provider_only_readers() -> InjectedReaderPorts:
    """Keep legacy candidates inert when only provider ports were supplied.

    Returns
    -------
    InjectedReaderPorts
        For example, a legacy child in a mixed snapshot receives no CLI read.
    """

    async def unavailable(_key: str, _basis: int, _evidence: object) -> None:
        """Leave the legacy projection unchanged without consulting a process."""

    return InjectedReaderPorts(unavailable, unavailable)
