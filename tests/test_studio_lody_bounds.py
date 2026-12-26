"""Verify the byte, deadline, concurrency and error-routing bounds of Lody reads.

Each test runs the real bounded reader against a real child executable, or
against the scripted ``lody`` stub, so a removed guard changes an observable
outcome rather than only a constant.
"""

import asyncio
import json
import sys
import typing as typ
from unittest import mock

import msgspec
import pytest
import pytest_asyncio
from studio_support import stub_lody_catalogues

from ishiban import studio_lody
from ishiban.lody import ReadLimits
from ishiban.protocol import ProtocolError
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import read_cached_lody_catalogues
from ishiban.studio_lody import StudioLodyReader

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox

    from ishiban.studio_lody import SyncOutcome

WORKSPACE_ID = "ws-1"
MACHINE_JSON = json.dumps({
    "ok": True,
    "workspaceId": WORKSPACE_ID,
    "items": [
        {
            "id": "m1",
            "name": "box",
            "onlineStatus": "online",
            "canUse": True,
            "availability": {},
            "protocolCapabilities": {},
            "quota": [],
        }
    ],
})
# Printing more than the patched byte cap, then exiting, must fail the read
# before the object completes. Without the cap the same object would succeed.
_OVERSIZED_BODY = f"import sys\nsys.stdout.write({MACHINE_JSON!r})\n"
# The reader's deadline, not this sleep, must end the read. The 60 s backstop
# only stops an orphaned child lingering if a broken bound never kills it.
_NEVER_ANSWERS_BODY = "import time\ntime.sleep(60)\n"
# Each child marks itself active, then waits for the test to create the release
# file. Active markers are therefore a live count of children in flight.
_GATED_TEMPLATE = """\
import os, pathlib, sys, time
gate = pathlib.Path(__GATE__)
(gate / f"active-{os.getpid()}").touch()
release_at = time.monotonic() + 60
while not (gate / "release").exists() and time.monotonic() < release_at:
    time.sleep(0.01)
(gate / f"active-{os.getpid()}").unlink()
sys.stdout.write(__PAYLOAD__)
sys.stdout.flush()
"""


@pytest_asyncio.fixture
async def cache(tmp_path: pathlib.Path) -> cabc.AsyncIterator[RemoteCacheStore]:
    """Provide an empty cache for one reader.

    Yields
    ------
    RemoteCacheStore
        A store that closes after the test.
    """
    store = RemoteCacheStore(tmp_path / "cache")
    await store.initialize()
    try:
        yield store
    finally:
        await store.close()


def _child_executable(directory: pathlib.Path, body: str) -> str:
    """Write a Python child executable that runs ``body`` for every read.

    Returns
    -------
    str
        Absolute path to the executable child.
    """
    script = directory / "lody"
    script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    script.chmod(0o700)
    return str(script)


def _decoder_raising(error: BaseException) -> cabc.Callable[..., typ.NoReturn]:
    """Return a catalogue decoder that fails every read with ``error``.

    Returns
    -------
    collections.abc.Callable[..., typing.NoReturn]
        Decoder accepting the reader's keyword-only workspace argument.
    """

    def _decode(data: bytes, *, expected_workspace_id: str) -> typ.NoReturn:
        """Fail the catalogue decode with the injected error."""
        _ = data, expected_workspace_id
        raise error

    return _decode


def _active_count(gate: pathlib.Path) -> int:
    """Count the child markers currently present in the gate directory.

    Returns
    -------
    int
        Number of children that have started and not yet released their slot.
    """
    return len(list(gate.glob("active-*")))


async def _await_active_children(
    gate: pathlib.Path, *, at_least: int, within_seconds: float
) -> int:
    """Poll the gate until ``at_least`` children are active or time runs out.

    The bound only limits how long a negative check waits. A correct reader
    never exceeds its cap, so the wait only ever ends early when a third child
    starts.

    Returns
    -------
    int
        Number of active child markers when polling stopped.
    """
    loop = asyncio.get_running_loop()
    ends_at = loop.time() + within_seconds
    count = _active_count(gate)
    while count < at_least and loop.time() < ends_at:
        await asyncio.sleep(0.01)
        count = _active_count(gate)
    return count


async def _refuse(
    reader: StudioLodyReader, cache: RemoteCacheStore, error: type[Exception]
) -> SyncOutcome:
    """Require exactly ``error`` from one read, then sync through the same reader.

    Returns
    -------
    SyncOutcome
        What the sync reports for that failure.
    """
    with pytest.raises(error) as raised:
        await reader.list_machines(WORKSPACE_ID, "leynos")
    assert type(raised.value) is error, "Raise no broader or narrower error."
    return await reader.sync_dispatch_catalogues(cache, WORKSPACE_ID, "leynos")


@pytest.mark.asyncio
async def test_oversized_catalogue_is_refused_and_warm_rows_survive(
    tmp_path: pathlib.Path,
    cache: RemoteCacheStore,
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An over-cap catalogue fails as a protocol error and keeps cached rows."""
    stub_lody_catalogues(cmd_mox)
    warm = await StudioLodyReader().sync_dispatch_catalogues(
        cache, WORKSPACE_ID, "leynos"
    )
    assert warm.error_category is None, "Warm-up sync must succeed first."
    monkeypatch.setattr(studio_lody, "LODY_CATALOGUE_MAX_BYTES", 64)
    oversized = StudioLodyReader(
        executable=_child_executable(tmp_path, _OVERSIZED_BODY)
    )
    outcome = await _refuse(oversized, cache, ProtocolError)
    cached = await read_cached_lody_catalogues(cache, WORKSPACE_ID)
    assert outcome.freshness == "stale", "Oversized sync must report stale."
    assert outcome.error_category == "protocol", (
        "Oversized output must map to the protocol category."
    )
    assert len(cached["machines"]) == 1, (
        "Oversized output must leave previously cached machines in place."
    )


@pytest.mark.asyncio
async def test_unanswered_read_is_cut_off_at_the_deadline(
    tmp_path: pathlib.Path,
    cache: RemoteCacheStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child that never answers fails as TimeoutError and a deadline outcome."""
    monkeypatch.setattr(studio_lody, "LODY_CATALOGUE_DEADLINE_SECONDS", 0.2)
    reader = StudioLodyReader(
        executable=_child_executable(tmp_path, _NEVER_ANSWERS_BODY)
    )
    outcome = await _refuse(reader, cache, TimeoutError)
    assert outcome.freshness == "stale", "A deadline miss must report stale."
    assert outcome.error_category == "deadline", (
        "A deadline miss must map to the deadline category."
    )


@pytest.mark.asyncio
async def test_catalogue_reads_never_exceed_two_children_but_do_overlap(
    tmp_path: pathlib.Path,
) -> None:
    """Four reads run in pairs: two children overlap and a third waits."""
    gate = tmp_path / "gate"
    gate.mkdir()
    body = _GATED_TEMPLATE.replace("__GATE__", repr(str(gate))).replace(
        "__PAYLOAD__", repr(MACHINE_JSON)
    )
    reader = StudioLodyReader(executable=_child_executable(tmp_path, body))
    reads = [
        asyncio.create_task(reader.list_machines(WORKSPACE_ID, "leynos"))
        for _ in range(4)
    ]
    try:
        overlap = await _await_active_children(gate, at_least=2, within_seconds=60)
        assert overlap >= 2, "Two catalogue reads must run at once."
        # Negative check: a third child may only start once a slot frees up.
        # A correct reader never reaches three, so this wait ends at its bound.
        held = await _await_active_children(gate, at_least=3, within_seconds=5)
        assert held == 2, "No more than two catalogue children may run at once."
        (gate / "release").touch()
        results = await asyncio.gather(*reads)
    finally:
        (gate / "release").touch()
        for read in reads:
            read.cancel()
    assert all(len(machines) == 1 for machines in results), (
        "Every queued read must still complete once a slot is free."
    )


@pytest.mark.asyncio
async def test_unlisted_catalogue_failure_propagates(
    cache: RemoteCacheStore,
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An error outside the listed categories escapes as the task group error."""
    stub_lody_catalogues(cmd_mox)
    monkeypatch.setattr(
        studio_lody, "decode_machines", _decoder_raising(RuntimeError("bug"))
    )
    with pytest.raises(ExceptionGroup) as raised:
        await StudioLodyReader().sync_dispatch_catalogues(cache, WORKSPACE_ID, "leynos")
    assert any(isinstance(error, RuntimeError) for error in raised.value.exceptions), (
        "The unlisted RuntimeError must reach the caller inside the group."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("step", [1, -1], ids=["listed-first", "unlisted-first"])
async def test_a_listed_failure_cannot_hide_an_unlisted_one(
    cache: RemoteCacheStore, step: int
) -> None:
    """Two reads can fail together, so the first error alone decides nothing."""
    errors = [OSError("pipe broke"), RuntimeError("bug")][::step]
    reader = StudioLodyReader()
    batch = mock.AsyncMock(side_effect=ExceptionGroup("reads", errors))
    with (
        mock.patch.object(reader, "_read_dispatch_batch", batch),
        pytest.raises(ExceptionGroup) as raised,
    ):
        await reader.sync_dispatch_catalogues(cache, WORKSPACE_ID, "leynos")
    assert list(raised.value.exceptions) == errors, "Report both failures."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        (OSError("pipe broke"), "cli"),
        (TimeoutError("late"), "deadline"),
        (ProtocolError("bad frame"), "protocol"),
        (msgspec.DecodeError("bad json"), "protocol"),
    ],
    ids=["os-error", "timeout", "protocol", "decode"],
)
async def test_listed_catalogue_failure_becomes_stale_outcome(
    cache: RemoteCacheStore,
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[BaseException, str],
) -> None:
    """Each listed failure type maps to its redacted category, not an exception."""
    error, expected_category = case
    stub_lody_catalogues(cmd_mox)
    monkeypatch.setattr(studio_lody, "decode_machines", _decoder_raising(error))
    outcome = await StudioLodyReader().sync_dispatch_catalogues(
        cache, WORKSPACE_ID, "leynos"
    )
    assert outcome.freshness == "stale", "A listed failure must report stale."
    assert outcome.error_category == expected_category, (
        "A listed failure must map to its fixed category."
    )


@pytest.mark.asyncio
async def test_catalogue_reads_carry_the_documented_budget(
    cmd_mox: CmdMox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catalogue reads pass 4 MiB, 30 s and the transport-log allowance through."""
    stub_lody_catalogues(cmd_mox)
    passed: list[ReadLimits] = []
    real_read = studio_lody.read_json_object

    async def _record_limits(
        args: cabc.Sequence[str],
        *,
        executable: str = "lody",
        limits: ReadLimits,
    ) -> bytes:
        """Record the limits, then delegate to the real bounded reader.

        Returns
        -------
        bytes
            The bounded object from the real reader.
        """
        passed.append(limits)
        return await real_read(args, executable=executable, limits=limits)

    monkeypatch.setattr(studio_lody, "read_json_object", _record_limits)
    await StudioLodyReader().list_machines(WORKSPACE_ID, "leynos")
    assert passed == [ReadLimits(4 * 1024 * 1024, 30.0, allow_transport_logs=True)], (
        "Catalogue reads must use 4 MiB, 30 s and transport-log allowance."
    )
    assert studio_lody.LODY_CATALOGUE_MAX_CONCURRENCY == 2, (
        "Catalogue reads must cap concurrent children at two."
    )
