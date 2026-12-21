"""Drive the coexistence rehearsal through supervised, read-only source ports.

The hosted source decodes controlled Lody records. The peer supplies only
application observations and a gated catalogue to order reconnect evidence.
"""

import asyncio
import dataclasses as dc
import functools
import json
import typing as typ
from unittest import mock

from lody_process_support import controlled_observer_lines
from test_protocol import event_line
from test_source_supervision import _event, _Pacing, _Source, _wait

from ishiban import lody_source
from ishiban.observation import (
    CataloguePage,
    DiscoveredSession,
    Observation,
    SourcePorts,
)
from ishiban.protocol import decode_catalogue
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    import pytest

    from ishiban.source_supervision import Checkpoint
    from ishiban.storage import Store

PEER = "simulated"
REMOTE = "second-workspace"
FIRST = "child"
SECOND = "sibling"


def hosted_ports(
    patch: pytest.MonkeyPatch, stdout: asyncio.StreamReader, *, returning: bool
) -> SourcePorts:
    """Supply hosted A and B through the Lody adapter.

    Returns
    -------
    SourcePorts
        The restarted collector also discovers hosted E.
    """
    sessions = [
        {"id": FIRST, "title": "Hosted A resumed" if returning else "Hosted A"},
        {"id": SECOND, "title": "Hosted B"},
    ]
    if returning:
        sessions.append({"id": "return", "title": "Hosted E"})
    wire = {"workspaceId": "w1", "ok": True, "sessions": sessions}
    page = decode_catalogue(json.dumps(wire).encode())
    patch.setattr(lody_source, "read_catalogue", mock.AsyncMock(return_value=page))
    patch.setattr(
        lody_source,
        "observer_lines",
        functools.partial(controlled_observer_lines, stdout=stdout),
    )
    stdout.feed_data(event_line(workspaceId="w1") + b"\n")
    _hosted_turn(stdout, 2, FIRST, "hosted-turn")
    return lody_source.LodySource("hosted").ports()


def _hosted_turn(
    stdout: asyncio.StreamReader, sequence: int, session: str, turn: str
) -> None:
    """Feed a real observer frame, for example B's progress during the outage."""
    stdout.feed_data(
        event_line(
            workspaceId="w1",
            sequence=sequence,
            type="turn.started",
            sessionId=session,
            userTurnId=turn,
            observedAt=sequence,
        )
        + b"\n"
    )


async def hosted_progress(store: Store, position: int) -> None:
    """Wait for the hosted transaction before checking independent peer progress."""
    hosted = store.journal(LEGACY_PROVIDER)
    async with asyncio.timeout(5):
        while True:
            if await hosted.checkpoint("stream") == position:
                return
            await asyncio.sleep(0.01)


@dc.dataclass(slots=True)
class Peer:
    """Coordinate the simulated source and controlled hosted observer."""

    source: _Source = dc.field(default_factory=lambda: _Source(REMOTE))
    pacing: _Pacing = dc.field(default_factory=_Pacing)
    stdout: asyncio.StreamReader = dc.field(default_factory=asyncio.StreamReader)
    catalogue_ready: asyncio.Event = dc.field(default_factory=asyncio.Event)

    def ports(self, checkpoint: Checkpoint) -> SourcePorts:
        """Attach the supervisor's checkpoint reader to every peer observation.

        Returns
        -------
        SourcePorts
            Controlled discovery with a queue-driven observer.
        """
        return SourcePorts(self, self.source.ports(checkpoint).observation)

    async def discover(self) -> CataloguePage:
        """Order the recovering turn before the incomplete reconnect catalogue.

        Returns
        -------
        CataloguePage
            C and D initially, then only C on reattachment.
        """
        sessions = [
            DiscoveredSession(id=FIRST, title="Simulated C"),
            DiscoveredSession(id=SECOND, title="Simulated D"),
        ]
        if self.source.attempts > 1:
            await self.catalogue_ready.wait()
            return CataloguePage(
                workspace_id=REMOTE, sessions=sessions[:1], complete=False
            )
        return CataloguePage(workspace_id=REMOTE, sessions=sessions)

    async def send(self, sequence: int, turn: str) -> None:
        """Advance the observer only after its previous record has been consumed."""
        self.source.accepted.clear()
        record = dc.replace(_event(REMOTE, sequence).event, user_turn_id=turn)
        self.source.queue.put_nowait(Observation(record))
        await asyncio.wait_for(self.source.accepted.wait(), timeout=5)

    async def recover(self, store: Store) -> dict[str, object]:
        """End the peer stream and observe B before allowing the next attachment.

        Returns
        -------
        dict[str, object]
            The peer health committed on reconnect.
        """
        self.source.queue.put_nowait(None)
        await _wait(store, "following", "disconnected")
        _hosted_turn(self.stdout, 3, SECOND, "healthy-progress")
        await hosted_progress(store, 3)
        self.pacing.reconnect.set()
        await self.send(3, "recovered-turn")
        self.catalogue_ready.set()
        return await _wait(store, "following", "following")
