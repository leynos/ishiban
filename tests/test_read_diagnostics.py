"""Keep read-only lookup diagnostics useful without logging source payloads."""

import asyncio
import json
import typing as typ
from unittest import mock

import msgspec
import pytest
from batch_activity_support import seed_unknown_sessions, show_member
from diagnostic_assertions import assert_warning_contract
from falcon import testing
from read_count_assertions import counted_reads
from sqlalchemy.exc import OperationalError
from storage_support import legacy_reads, opened_store

from ishiban.api import create_app
from ishiban.cached_lody_reads import CachedLodyReads, CachedReadPolicy
from ishiban.diagnostics import identity_tag
from ishiban.protocol import ProtocolError
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.session_recency_api import SessionRecencyResource
from ishiban.session_show import SessionShowReader

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox

POLICY = CachedReadPolicy(4, 1, 300.0, 30.0)
PRIVATE = "DO_NOT_LOG_SOURCE_DETAILS"


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (OSError(PRIVATE), "cli"),
        (TimeoutError(PRIVATE), "deadline"),
        (ProtocolError(PRIVATE), "protocol"),
        (msgspec.DecodeError(PRIVATE), "protocol"),
    ],
)
@pytest.mark.asyncio
async def test_metadata_failure_categories_are_redacted_and_cached(
    caplog: pytest.LogCaptureFixture, error: Exception, category: str
) -> None:
    """Failures expose fixed categories once without IDs or exception messages."""
    reader = CachedLodyReads[str, str](
        POLICY, lambda: 0.0, mock.AsyncMock(side_effect=error)
    )
    try:
        assert await reader.read(PRIVATE) is None, "Failed reads stay unavailable."
        assert await reader.read(PRIVATE) is None, "Negative cache hits stay quiet."
    finally:
        await reader.close()

    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.cached_lody_reads",
                f"Lody metadata unavailable category={category}",
            )
        ],
        secrets=(PRIVATE,),
    )


@pytest.mark.asyncio
async def test_unexpected_exception_propagates_without_caching_or_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A programming error escapes, retries and never becomes a diagnostic."""
    error = RuntimeError(PRIVATE)
    load = mock.AsyncMock(side_effect=error)
    reader = CachedLodyReads(POLICY, lambda: 0.0, load)
    try:
        with pytest.raises(RuntimeError) as first:
            await reader.read(PRIVATE)
        with pytest.raises(RuntimeError):
            await reader.read(PRIVATE)
    finally:
        await reader.close()

    assert first.value is error, "The original programming error must propagate."
    assert load.await_count == 2, (
        "An unexpected error must not enter the negative cache."
    )
    assert_warning_contract(caplog, [], secrets=(PRIVATE,))


@pytest.mark.asyncio
async def test_capacity_diagnostic_does_not_discard_the_admitted_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Capacity rejection stays separate from the successful in-flight sibling."""
    started = asyncio.Event()
    release = asyncio.Event()
    now = [0.0]

    async def load(_key: str) -> str | None:
        """Hold the single slot until the test releases its admitted read.

        Returns
        -------
        str or None
            The resolved test value after its release signal.
        """
        started.set()
        await release.wait()
        return "resolved"

    reader = CachedLodyReads(POLICY, lambda: now[0], load)
    admitted = asyncio.create_task(reader.read("admitted"))
    rejected = (PRIVATE, "second-private-id", "third-private-id", "fourth-private-id")
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        for key in rejected[:3]:
            assert await reader.read(key) is None, (
                "A full cache owner rejects new work."
            )
        now[0] = 30.0
        assert await reader.read(rejected[3]) is None, (
            "Admission remains bounded when the warning interval expires."
        )
        release.set()
        assert await admitted == "resolved", (
            "Rejected work must not cancel its sibling."
        )
    finally:
        await reader.close()
        await asyncio.gather(admitted, return_exceptions=True)

    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.cached_lody_reads",
                "Lody metadata unavailable category=capacity",
            ),
            (
                "ishiban.cached_lody_reads",
                "Lody metadata unavailable category=capacity suppressed=2",
            ),
        ],
        secrets=rejected,
    )


@pytest.mark.asyncio
async def test_recency_storage_failure_keeps_sibling_and_redacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    cmd_mox: CmdMox,
) -> None:
    """One failed projection yields one unavailable frame and one storage warning."""
    cmd_mox.spy("lody").runs(show_member)
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["healthy"])
        original = store.session_projection

        async def projection(session_id: str) -> dict[str, object] | None:
            """Fail only the private member's projection read.

            Returns
            -------
            dict[str, object] or None
                The ordinary projection for every other identity.

            Raises
            ------
            OperationalError
                For the private member, without exposing its identity.
            """
            if session_id == PRIVATE:
                raise OperationalError("SELECT", {}, Exception(PRIVATE))
            return await original(session_id)

        monkeypatch.setattr(store, "session_projection", projection)
        reader = SessionShowReader(store.workspace_id, "leynos")
        try:
            resource = SessionRecencyResource(
                legacy_reads(store, ReadCapabilities(recency=reader.read)),
            )
            frames = [
                json.loads(frame)
                async for frame in resource._stream_results(["healthy", PRIVATE])
            ]
        finally:
            await reader.close()

    by_id = {frame["sessionId"]: frame for frame in frames}
    failed = by_id[PRIVATE]
    healthy = by_id["healthy"]
    assert failed["outcome"] == "unavailable", (
        "Storage failure must stay a partial result."
    )
    assert failed["lastActivityEventId"] == 0, (
        "An unread projection must echo a zero execution watermark."
    )
    assert healthy["outcome"] == "available", (
        "A storage failure in one member must not discard its sibling."
    )
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.session_recency_api",
                "Session recency unavailable category=storage",
            )
        ],
        secrets=(PRIVATE,),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route", [f"/sessions/{PRIVATE}/agent", f"/session-agent?sessionId={PRIVATE}"]
)
async def test_agent_projection_failure_has_no_confirmed_identity(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, route: str
) -> None:
    """A failed initial read cannot confirm a revision or start an owner lookup."""
    failure = OperationalError("private SQL", {}, Exception(PRIVATE))
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, [PRIVATE])
        async with testing.ASGIConductor(create_app(store)) as api:
            with (
                mock.patch.object(store, "session_projection", side_effect=failure),
                mock.patch.object(SessionReads, "lookup") as lookup,
                counted_reads("agent_projection.http_503"),
            ):
                response = await api.simulate_get("/api/v1" + route)
            lookup.assert_not_awaited()
    assert response.status_code == 503, "The requested identity remains unverified."
    assert response.json == {
        "title": "503 Service Unavailable",
        "description": "Session metadata storage is unavailable.",
    }, "Never invent an agent frame or expose storage details."
    warning = (
        "operation=agent.projection category=storage error=OperationalError "
        f"workspace_tag={identity_tag('w1')} session_tag={identity_tag(PRIVATE)}"
    )
    assert_warning_contract(
        caplog, [("ishiban.session_reads", warning)], secrets=(PRIVATE, "private SQL")
    )
