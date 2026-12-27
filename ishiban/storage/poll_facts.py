"""Give quiet-session polls the few stored facts that they need.

``PollFacts`` is the queue's whole view of storage: two queries and the
commands ``settle`` and ``record_checked_turn``. Each reports a database outage as
``StorageUnavailableError``.
"""

import dataclasses as dc
import typing as typ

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

    async def record_checked_turn(self, session: QuietSession) -> None:
        """Save a completed background check so a restart will not repeat it."""
        await storage_call(save_checked_turn(self.store.registry, session))

    async def settle(self, session: QuietSession) -> bool:
        """Keep a final answer, so that a restart does not ask again.

        Returns
        -------
        bool
            False when an update overtook the answer.
        """
        return await storage_call(save_settled(self.store.registry, session))
