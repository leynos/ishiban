"""Give quiet-session polls the few stored facts that they need.

``PollFacts`` is the queue's whole view of storage: two queries and the
commands behind ``record``. Each reports a database outage as
``StorageUnavailableError``.
"""

import dataclasses as dc
import typing as typ

from ishiban.quiet_queue import PollKind, PollOutcome
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.quiet_rows import load_live_activity, load_quiet_rows
from ishiban.storage.settled_sessions import save_checked_turn, save_settled

if typ.TYPE_CHECKING:
    from ishiban.quiet_queue import QuietSession, SessionActivity
    from ishiban.quiet_selection import QuietRow
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class PollFacts:
    """Read session facts and keep final answers for one workspace."""

    store: Store

    async def load(self) -> list[QuietRow]:
        """Query every session that a poll may read.

        Returns
        -------
        list[QuietRow]
            Archived and removed sessions are absent.
        """
        registry = self.store.registry
        return await storage_call(
            load_quiet_rows(registry.engine, registry.workspace_id)
        )

    async def observe(self, session_id: str) -> SessionActivity | None:
        """Query a chosen session's activity again before its process starts.

        Returns
        -------
        SessionActivity or None
            None when the session has been archived or removed since.
        """
        registry = self.store.registry
        return await storage_call(
            load_live_activity(registry.engine, registry.workspace_id, session_id)
        )

    async def record(self, session: QuietSession, outcome: PollOutcome) -> None:
        """Keep what a restarted collector would otherwise ask again.

        For example, a background check of an idle session also covers the
        turn that has just finished there. A skipped poll established nothing.
        """
        if outcome is PollOutcome.SKIPPED:
            return
        if outcome is PollOutcome.SETTLED:
            # An update can overtake the answer, which is then not stored. The next
            # scan sees that update and starts the wait again, so nothing is lost.
            await self.settle(session)
        if session.kind is PollKind.BACKGROUND and session.has_unchecked_turn:
            await storage_call(save_checked_turn(self.store.registry, session))

    async def settle(self, session: QuietSession) -> bool:
        """Keep a final answer, so that a restart does not ask again.

        Returns
        -------
        bool
            False when an update overtook the answer.
        """
        return await storage_call(save_settled(self.store.registry, session))
