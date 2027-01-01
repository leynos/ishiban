"""Verify the CLI's shared Lody budget across roles and interpreter boundaries."""

import asyncio
import dataclasses as dc
import multiprocessing
import typing as typ
from unittest import mock

import pytest
from lody_process_support import create_fake_lody
from serve_process_support import serve_command

from ishiban import cli
from ishiban.lody import read_json_value
from ishiban.lody_admission import ACTIVE, DeferredError, shared_budget
from ishiban.lody_budget import Lane

if typ.TYPE_CHECKING:
    import pathlib
    from multiprocessing.synchronize import Barrier

_SELECTOR = "fixture"


def _entry_read(role: str, directory: pathlib.Path, executable: pathlib.Path) -> None:
    """Replace only the long-lived worker with a bounded fixture command."""
    dirs = cli.CommandDirectories(state_directory=directory)

    async def read(*_args: object) -> None:
        """Use the entrypoint's own admission context without setting one."""
        command = "show" if role == "serve" else "status"
        await read_json_value((str(executable), "session", command, "--", role))

    def listener(*_args: object, **_kwargs: object) -> None:
        """Run the API-side read without opening a listening socket."""
        asyncio.run(read())

    if role == "serve":
        with mock.patch.object(cli.board_server, "run", listener):
            cli.serve(directories=dirs, web_root=directory / "web")
    else:
        with mock.patch.object(cli, "collect_workspace", read):
            asyncio.run(
                cli.collect(workspace=_SELECTOR, directories=dirs, github=False)
            )


@pytest.mark.parametrize(
    ("first", "second"), [("collect", "serve"), ("serve", "collect")]
)
def test_command_refusal_reaches_the_other_role(
    tmp_path: pathlib.Path, first: str, second: str
) -> None:
    """A workspace refusal survives command teardown and a state override."""
    asyncio.run(serve_command(tmp_path, 8765))
    refusal = '{"ok":false,"error":{"streamsContext":{"originalCode":"rate_limited"}}}'
    executable, calls = create_fake_lody(tmp_path, f"payload={refusal!r}")
    directories = {"collect": tmp_path / "collector", "serve": tmp_path}
    _entry_read(first, directories[first], executable)
    after_first = ACTIVE.get()
    with pytest.raises(DeferredError, match="shared workspace budget"):
        _entry_read(second, directories[second], executable)
    assert (after_first, ACTIVE.get()) == (None, None), (
        "Both the started and the deferred command must release their context."
    )
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 1, (
        "The second role must defer before starting its own command."
    )


def _probe(directory: pathlib.Path, role: str, barrier: Barrier) -> None:
    """Publish one worker's reservation token, or zero for a deferral."""
    with shared_budget(directory, _SELECTOR, interactive=role == "serve"):
        gate = ACTIVE.get()
        assert gate is not None, "The child must bind its own admission context."
        controlled = dc.replace(gate, clock=lambda: 1300.0)
        barrier.wait(timeout=30)
        try:
            token = asyncio.run(controlled.start(Lane("session.show")))
        except DeferredError:
            token = 0
    (directory.parent / role).write_text(str(token), encoding="utf-8")


def test_one_half_open_reservation_across_processes(tmp_path: pathlib.Path) -> None:
    """Race two fresh interpreters at the exact end of a five-minute cooldown."""
    directory = tmp_path / "ishiban"
    with shared_budget(directory, _SELECTOR):
        gate = ACTIVE.get()
        assert gate is not None, "Bind the workspace before recording its refusal."
        asyncio.run(gate.apply(lambda state: state.refusal(1000, 0, 0)))
    # A spawn context cannot inherit the parent's event loop or admission object.
    context = multiprocessing.get_context("spawn")
    roles = ("collect", "serve")
    barrier = context.Barrier(len(roles))
    workers = [
        context.Process(target=_probe, args=(directory, role, barrier))
        for role in roles
    ]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=60)
            assert worker.exitcode == 0, "Each competing worker must finish cleanly."
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()
    tokens = [(tmp_path / role).read_text(encoding="utf-8") for role in roles]
    assert sorted(tokens) == ["0", "1"], "Only one process can claim the first probe."
    deadline = asyncio.run(gate.apply(lambda state: state.next_start))
    assert deadline == 1360, "The parent must see the recovering worker's slow pace."
