"""Bounded NDJSON activity batches resolve visible sessions independently."""

import asyncio
import dataclasses as dc
import json
import logging
import typing as typ
from unittest import mock

import msgspec
import pytest
from batch_activity_support import (
    post_with_workspace_identity,
    remember_idle_activity,
    seed_unknown_sessions,
)
from falcon import testing
from read_count_assertions import counted_reads
from sqlalchemy.exc import OperationalError
from storage_support import legacy_reads, opened_store

from ishiban import domain, lazy_activity
from ishiban.activity_resolution import StoredActivity
from ishiban.activity_sidecar import activity_resolver
from ishiban.api import create_app
from ishiban.batch_activity_api import (
    MAX_ACTIVITY_FRAME_BYTES,
    BatchSessionActivityResource,
    _encode_frame,
)
from ishiban.diagnostics import identity_tag
from ishiban.public_projection import public_session
from ishiban.session_reads import ReadCapabilities
from ishiban.storage.session_queries import captured_projection

if typ.TYPE_CHECKING:
    import pathlib


class _BlockingActivity(lazy_activity.LazyActivity):
    """Expose cancellation of a waiter owned by the batch response stream."""

    def __init__(self) -> None:
        """Create request-waiter lifecycle signals for the streaming test."""
        super().__init__("w1", "w1")
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self._release = asyncio.Event()

    async def read(
        self, session_id: str, revision: int, *, catalogue_revision: int | None = None
    ) -> domain.ObservedSession | None:
        """Wait until the response stream cancels the pending lookup.

        Returns
        -------
        ObservedSession or None
            ``None`` after release; normally cancellation stops this wait.

        Raises
        ------
        asyncio.CancelledError
            When the response stream closes while this lookup is pending.
        """
        _ = session_id, revision, catalogue_revision
        self.started.set()
        try:
            await self._release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return None


def assert_batch_response(response: testing.Result, calls: list[str]) -> None:
    """Check streamed cache, fresh, unavailable and missing-member frames.

    For example, the cached s1 frame must precede any cold Lody member.
    """
    assert response.status_code == 200, "The batch endpoint must be mounted."
    assert response.headers.get("content-type", "").startswith(
        "application/x-ndjson"
    ), "Batch results must use NDJSON framing."
    assert response.headers.get("x-accel-buffering") == "no", (
        "Proxy buffering must be disabled so completed lookups can stream."
    )
    frames = [json.loads(line) for line in response.content.splitlines()]
    assert frames[0]["sessionId"] == "s1", (
        "Cached results must be streamed before fresh observer lookups."
    )
    assert {frame["sessionId"] for frame in frames} == {"missing", "s1", "s2", "s3"}, (
        "Input duplicates must collapse while every unique identifier gets a frame."
    )
    assert all(frame["workspaceId"] == "w1" for frame in frames), (
        "Each frame must carry the store's workspace identity."
    )
    by_session = {frame["sessionId"]: frame["session"] for frame in frames}
    assert by_session["s1"]["state"] == "idle", (
        "A valid cached projection must be returned as a successful frame."
    )
    assert by_session["s1"]["activitySource"] == "lazy", (
        "Cached activity must retain its lazy provenance."
    )
    assert by_session["s2"]["state"] == "running", (
        "Fresh Lody evidence must be returned for a successful batch member."
    )
    assert by_session["s2"]["activitySource"] == "lazy", (
        "Fresh activity must be labelled as lazy evidence."
    )
    assert by_session["s3"] is None, "An unavailable member must not abort the batch."
    assert by_session["missing"] is None, "A missing member must yield a null frame."
    assert set(calls) == {"s2", "s3"}, "Cache hits and missing sessions must skip Lody."


@pytest.mark.asyncio
async def test_batch_route_returns_unique_frames_for_each_completed_lookup(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cached, fresh, unavailable and missing members coexist in one batch."""
    calls: list[str] = []

    async def read(
        _activity: lazy_activity.LazyActivity, session_id: str, _revision: int
    ) -> domain.ObservedSession | None:
        """Return s2's fresh result and leave all other reads unavailable.

        Returns
        -------
        ObservedSession or None
            A persisted running session for s2, otherwise ``None``.
        """
        calls.append(session_id)
        await asyncio.sleep(0)
        if session_id == "s2":
            return domain.ObservedSession(
                session_id="s2",
                machine_id="machine-1",
                title="Fresh session s2",
                state="running",
                source="persisted",
                freshness="synced",
                latest_turn=domain.Turn("turn-s2", "running"),
            )
        return None

    monkeypatch.setattr(lazy_activity.LazyActivity, "read", read)
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1", "s2", "s3"])
        await remember_idle_activity(store, "s1")
        baseline = await store.snapshot()
        journal_before = await store.events(0)
        async with testing.ASGIConductor(create_app(store)) as conductor:
            response = await conductor.simulate_post(
                "/api/v1/sessions/activity",
                body=json.dumps({"sessionIds": ["s1", "s1", "s2", "s3", "missing"]}),
                headers={"content-type": "application/json"},
            )
            snapshot_after = await store.snapshot()
            journal_after = await store.events(0)

    assert_batch_response(response, calls)
    assert snapshot_after == baseline, "Batch enrichment must not change journal state."
    assert journal_after == journal_before, "Batch enrichment must not append events."


@pytest.mark.asyncio
async def test_duplicate_cached_ids_keep_their_first_request_order(
    tmp_path: pathlib.Path,
) -> None:
    """Cached duplicate inputs produce one frame in first-occurrence order."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1", "s2"])
        await remember_idle_activity(store, "s1")
        await remember_idle_activity(store, "s2")
        async with testing.ASGIConductor(create_app(store)) as conductor:
            response = await conductor.simulate_post(
                "/api/v1/sessions/activity",
                body=json.dumps({"sessionIds": ["s2", "s1", "s2"]}),
                headers={"content-type": "application/json"},
            )

    frames = [json.loads(line) for line in response.content.splitlines()]
    assert [frame["sessionId"] for frame in frames] == ["s2", "s1"], (
        "Deduplication must preserve the first occurrence of each ID."
    )


@pytest.mark.parametrize(
    ("body", "status_code"),
    [
        (b"{", 400),
        (b"{}", 400),
        (b'{"sessionIds":"s1"}', 400),
        (b'{"sessionIds":[1]}', 400),
        (json.dumps({"sessionIds": [f"s{index}" for index in range(9)]}).encode(), 400),
        (b'{"sessionIds":[""]}', 400),
        (json.dumps({"sessionIds": ["s" * 257]}).encode(), 400),
        (b'{"sessionIds":["s\\u0000x"]}', 400),
        (b" " * 8_193, 413),
    ],
)
@pytest.mark.asyncio
async def test_batch_rejects_invalid_or_oversized_request(
    tmp_path: pathlib.Path, body: bytes, status_code: int
) -> None:
    """Malformed shapes and IDs return 400; oversized bodies return 413."""
    async with (
        opened_store(tmp_path) as store,
        testing.ASGIConductor(create_app(store)) as conductor,
    ):
        response = await conductor.simulate_post(
            "/api/v1/sessions/activity",
            body=body,
            headers={"content-type": "application/json"},
        )
    assert response.status_code == status_code, (
        "Invalid activity batch input must be rejected before observation."
    )


@pytest.mark.asyncio
async def test_batch_rejects_unrepresentable_identity_before_stream(
    tmp_path: pathlib.Path,
) -> None:
    """A workspace identity too large for its marker fails before streaming."""
    response = await post_with_workspace_identity(
        tmp_path, "界" * 400_000, "/api/v1/sessions/activity"
    )
    assert response.status_code == 413, (
        "An unrepresentable common identity must fail before opening NDJSON."
    )
    assert len(response.content) < 8_192, (
        "The preflight error must be bounded and contain no workspace identity."
    )


def test_batch_frame_limit_counts_utf8_bytes_and_newline() -> None:
    """An exact-byte frame fits; one additional UTF-8 character yields a marker."""
    base: dict[str, object] = {"sessionId": "s1", "activeTurns": [], "title": ""}
    frame = {"workspaceId": "w1", "sessionId": "s1", "session": public_session(base)}
    base_size = len(msgspec.json.encode(frame) + b"\n")
    title = "a" * (MAX_ACTIVITY_FRAME_BYTES - base_size)
    exact = captured_projection({**base, "title": title})
    encoded = _encode_frame("w1", "s1", exact)
    assert len(encoded) == MAX_ACTIVITY_FRAME_BYTES, (
        "The newline is included in the allowed UTF-8 frame budget."
    )
    larger = captured_projection({**base, "title": title + "é"})
    oversized = _encode_frame("w1", "s1", larger)
    assert json.loads(oversized)["outcome"] == "response_too_large", (
        "A multibyte character over the limit must yield a typed marker."
    )
    assert len(oversized) < MAX_ACTIVITY_FRAME_BYTES, (
        "The replacement marker must itself remain bounded."
    )


@pytest.mark.asyncio
async def test_closing_stream_cancels_owned_lookup_waiters(
    tmp_path: pathlib.Path,
) -> None:
    """Disconnecting after a cached frame reaps pending request waiters."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1", "s2"])
        await remember_idle_activity(store, "s1")
        activity = _BlockingActivity()
        stream = BatchSessionActivityResource(
            activity_resolver(
                store, legacy_reads(store, ReadCapabilities(activity=activity.read))
            ),
        )._stream_results(["s1", "s2"])
        try:
            first_frame = json.loads(await anext(stream))
            assert first_frame["sessionId"] == "s1", (
                "The cached frame must be available before waiting for the cold lookup."
            )
            await asyncio.wait_for(activity.started.wait(), timeout=1)
        finally:
            await stream.aclose()
    assert activity.cancelled.is_set(), (
        "Closing the response stream must cancel its outstanding waiter task."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["preparation", "resolution"])
async def test_batch_retains_cache_hit_during_projection_failure(
    tmp_path: pathlib.Path,
    phase: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failures before and after cache restoration leave a sibling available."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1", "s2"])
        await remember_idle_activity(store, "s1")
        reads = legacy_reads(store, ReadCapabilities())
        lookup = store.session_projection
        failure_at = 1 if phase == "preparation" else 3
        calls: list[str] = []

        async def projection(session_id: str) -> dict[str, object] | None:
            """Fail the first or second cold lookup.

            Returns
            -------
            dict or None
                For example, the cached member always returns its stored row.

            Raises
            ------
            OperationalError
                When the selected cold lookup encounters a busy database.
            """
            calls.append(session_id)
            if len(calls) == failure_at:
                raise OperationalError("projection", {}, Exception("busy"))
            return await lookup(session_id)

        with (
            counted_reads("batch_activity.failed_member"),
            mock.patch.object(store, "session_projection", projection),
        ):
            resource = BatchSessionActivityResource(activity_resolver(store, reads))
            frames = [
                json.loads(frame)
                async for frame in resource._stream_results(["s2", "s1"])
            ]
        expected = ["s2", "s1", "s2"] if phase == "resolution" else ["s2", "s1"]
        assert calls == expected, "Never retry a failed lookup."
        assert frames[0]["session"]["state"] == "idle", "Keep the cached sibling."
        assert frames[1]["sessionId"] == "s2", "Identify the failed member."
        assert frames[1]["session"] is None, "Isolate the storage failure."
    _assert_projection_warning(caplog)


def _assert_projection_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Report exactly the failed batch member without SQL or raw identifiers."""
    (warning,) = caplog.records
    assert warning.name == "ishiban.session_reads", "Use the owner-read logger."
    assert warning.levelno == logging.WARNING, "Make the member failure visible."
    expected = (
        "operation=batch_activity.projection category=storage error=OperationalError "
        f"workspace_tag={identity_tag('w1')} session_tag={identity_tag('s2')}"
    )
    assert warning.message == expected, "Emit only the class and pseudonymous tags."
    assert warning.exc_info is None, "Keep SQL and parameters private."


@pytest.mark.asyncio
@pytest.mark.parametrize("cache_available", [True, False])
async def test_batch_preparation_partitions_stored_evidence(
    tmp_path: pathlib.Path,
    *,
    cache_available: bool,
) -> None:
    """An unavailable member cannot remove its siblings from the batch plan."""
    cold = captured_projection({"sessionId": "cold", "state": "unknown"})
    warm = captured_projection({"sessionId": "warm", "state": "unknown"})
    cached = captured_projection({"sessionId": "warm", "state": "idle"})
    failure = domain.StorageUnavailableError("unavailable")
    known = captured_projection({"sessionId": "known", "state": "running"})
    projection = mock.AsyncMock(side_effect=[cold, failure, known, warm, None])
    restore = mock.AsyncMock(
        return_value=[
            StoredActivity(projection=cold, cached=False),
            StoredActivity(projection=cached, cached=True),
        ]
    )
    cache_failure = domain.StorageUnavailableError("cache")
    if not cache_available:
        restore = mock.AsyncMock(side_effect=cache_failure)
    async with opened_store(tmp_path) as store:
        resolver = dc.replace(
            activity_resolver(store, legacy_reads(store, ReadCapabilities())),
            projection=projection,
            restore=restore,
        )
        batch = await resolver.prepare_batch([
            "cold",
            "failed",
            "known",
            "warm",
            "missing",
        ])
    restore.assert_awaited_once_with([cold, warm])
    assert batch.immediate == ["known", "missing"], "Skip ineligible sessions."
    if not cache_available:
        assert batch.failed == {
            "failed": failure,
            "cold": cache_failure,
            "warm": cache_failure,
        }, "A cache failure affects only the restoration candidates."
        assert not batch.pending, "Never observe a failed cache read."
        assert not batch.cached, "No entries were restored."
        return
    assert batch.cached == [("warm", cached)], "Keep restored evidence."
    assert batch.pending == ["cold"], "Observe only cache misses."
    assert batch.failed == {"failed": failure}, "Retain the original storage failure."
