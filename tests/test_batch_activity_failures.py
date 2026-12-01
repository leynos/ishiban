"""Operational storage failures must not discard other streamed members."""

import asyncio
import sqlite3
import typing as typ

import pytest
from batch_activity_support import (
    members_by_id,
    persisted_observation,
    seed_unknown_sessions,
)
from cmd_mox import Invocation, Response
from diagnostic_assertions import assert_warning_contract
from falcon import testing
from sqlalchemy.exc import OperationalError
from storage_support import opened_store

from ishiban.api import create_app
from ishiban.domain import ObservedSession
from ishiban.lazy_activity import LazyActivity
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox


@pytest.mark.asyncio
async def test_one_storage_failure_preserves_other_batch_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locked sidecar for one member leaves its neighbour available."""
    original = Store.remember_activity

    async def remember(
        store: Store, projection: dict[str, object]
    ) -> dict[str, object] | None:
        """Fail one cache write while retaining the ordinary neighbour path.

        Returns
        -------
        dict[str, object] or None
            The saved neighbour projection.

        Raises
        ------
        OperationalError
            If the member is the simulated locked-cache identity.
        """
        if projection["sessionId"] == "locked":
            raise OperationalError("insert", {}, sqlite3.OperationalError("locked"))
        return await original(store, projection)

    async def read(
        _service: LazyActivity, session_id: str, _revision: int
    ) -> ObservedSession:
        """Resolve persisted activity independently of the failing cache write.

        Returns
        -------
        ObservedSession
            Persisted idle activity for the supplied identity.
        """
        await asyncio.sleep(0)
        return ObservedSession(session_id=session_id, source="persisted", state="idle")

    monkeypatch.setattr(Store, "remember_activity", remember)
    monkeypatch.setattr(LazyActivity, "read", read)
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["locked", "healthy"])
        baseline = await store.snapshot()
        async with testing.ASGIConductor(create_app(store)) as conductor:
            response = await conductor.simulate_post(
                "/api/v1/sessions/activity", json={"sessionIds": ["locked", "healthy"]}
            )
            by_id = members_by_id(response)
            assert by_id["locked"] is None, (
                "A failed cache write must become unavailable."
            )
            healthy = by_id["healthy"]
            assert healthy is not None, "A successful member must carry a projection."
            assert healthy["state"] == "idle", (
                "An independent completed member must still reach the client."
            )
            assert await store.snapshot() == baseline, (
                "The journal must remain unchanged."
            )


@pytest.mark.asyncio
async def test_expected_observer_failure_keeps_sibling_and_logs_one_category(
    tmp_path: Path, cmd_mox: CmdMox, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed observation becomes null while its sibling remains available."""
    private = "DO_NOT_LOG_OBSERVER_IDENTITY"

    def observe(invocation: Invocation) -> Response:
        """Fail one member and return persisted idle activity for its sibling.

        Returns
        -------
        Response
            A bounded observer response for the requested test identity.
        """
        session_id = invocation.args[-1]
        if session_id == private:
            return Response(stdout=private, stderr=private, exit_code=1)
        return persisted_observation(session_id, state="idle")

    cmd_mox.spy("lody").runs(observe)
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, [private, "healthy"])
        baseline = await store.snapshot()
        async with testing.ASGIConductor(create_app(store)) as conductor:
            response = await conductor.simulate_post(
                "/api/v1/sessions/activity",
                json={"sessionIds": [private, "healthy"]},
            )
            after = await store.snapshot()
        assert after == baseline, (
            "A partial batch read must leave the journal unchanged."
        )

    by_id = members_by_id(response)
    assert by_id[private] is None, (
        "An expected observation failure must become an unavailable member."
    )
    healthy = by_id["healthy"]
    assert healthy is not None, "A successful member must carry a projection."
    assert healthy["state"] == "idle", (
        "A failed member must not discard its successful sibling."
    )
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.cached_lody_reads",
                "Lody metadata unavailable category=protocol",
            )
        ],
        secrets=(private,),
    )
