"""Use Lody's local session list between hourly online reads (#235)."""

import json
import typing as typ

import pytest
from lody_process_support import create_fake_lody
from test_lody_admission import Clock

from ishiban import lody_membership
from ishiban.lody_admission import ACTIVE, Admission, DeferredError
from ishiban.lody_source import LodySource
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import pathlib


def _listing(workspace: str = "ws", **titles: str) -> str:
    """Write the payload of a complete list, for example ``a="Title"``.

    Returns
    -------
    str
        Python source for ``create_fake_lody``.
    """
    sessions = [{"id": name, "title": title} for name, title in titles.items()]
    page = {"ok": True, "workspaceId": workspace, "sessions": sessions}
    return f"payload={json.dumps(page)!r}"


def _source(directory: pathlib.Path, listing: str) -> LodySource:
    """Read ``listing`` through a real child process.

    Returns
    -------
    LodySource
        A source that shares the budget of the active admission.
    """
    executable, _ = create_fake_lody(directory, listing)
    return LodySource("ws", str(executable))


async def _assert_unverified(source: LodySource) -> None:
    """Expect the list to be refused as possibly incomplete."""
    with pytest.raises(ProtocolError, match="lacks verified sessions"):
        await source.discover()


@pytest.mark.asyncio
async def test_a_changed_local_list_is_used_between_online_reads(
    tmp_path: pathlib.Path,
) -> None:
    """New facts and sessions count. A lost session means an incomplete list."""
    executable, calls = create_fake_lody(tmp_path, _listing(a="Old", b="Kept"))
    source = LodySource("ws", str(executable))
    clock = Clock()
    with ACTIVE.set(Admission(tmp_path, clock=clock)):
        await source.discover()
        with pytest.raises(DeferredError):
            await source.discover()
        clock.now += 300
        create_fake_lody(tmp_path, _listing(a="New", b="Kept", c="Added"))
        page = await source.discover()
        assert page.is_cached, "Label local metadata."
        assert page.complete, "The list still has every verified session."
        assert [row.title for row in page.sessions] == ["New", "Kept", "Added"], (
            "Use the changed facts."
        )
        clock.now += 300
        await _assert_unverified(_source(tmp_path, _listing(a="New", c="Added")))
    assert calls.read_text(encoding="utf-8").count("--offline") == 2, (
        "Only the initial read syncs."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("online", "local"),
    [
        (_listing("first"), _listing("second")),
        (_listing("first", a="One"), _listing("second", a="One")),
        (_listing("first", second="One"), _listing("second", first="One")),
    ],
    ids=["empty", "same-sessions", "swapped-ids"],
)
async def test_a_local_list_of_another_workspace_is_rejected(
    tmp_path: pathlib.Path, online: str, local: str
) -> None:
    """Start-up can take its identity from this list, so it must be the same."""
    clock = Clock()
    with ACTIVE.set(Admission(tmp_path, clock=clock)):
        await _source(tmp_path, online).discover()
        clock.now += 300
        await _assert_unverified(_source(tmp_path, local))


@pytest.mark.asyncio
async def test_the_shared_file_holds_no_id_or_title(tmp_path: pathlib.Path) -> None:
    """The file outlives the process, so it stores only short digests."""
    listing = _listing("private-workspace", private_session="Private title")
    state = tmp_path / "state"
    state.mkdir()
    with ACTIVE.set(Admission(state, clock=Clock())):
        await _source(tmp_path, listing).discover()
    stored = b"".join(path.read_bytes() for path in state.iterdir())
    assert b"members" in stored, "Record the list that was read."
    assert b"rivate" not in stored, "Keep names out of the file."


@pytest.mark.asyncio
async def test_a_very_long_list_cannot_fill_the_shared_file(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the limit, only an online read counts as complete."""
    monkeypatch.setattr(lody_membership, "_MEMBER_LIMIT", 2)
    source = _source(tmp_path, _listing(a="One", b="Two"))
    clock = Clock()
    gate = Admission(tmp_path, clock=clock)
    with ACTIVE.set(gate):
        assert len((await source.discover()).sessions) == 2, "Use the online list."
        assert await gate.inspect(lambda state: state.members) is None, "Store none."
        clock.now += 300
        await _assert_unverified(source)


@pytest.mark.asyncio
async def test_a_budget_without_membership_waits_for_an_online_read(
    tmp_path: pathlib.Path,
) -> None:
    """An earlier version recorded no sessions, so nothing was verified."""
    clock = Clock()
    gate = Admission(tmp_path, clock=clock)
    await gate.apply(
        lambda state: state.fresh.update({"session.list": clock.now + 3600})
    )
    with ACTIVE.set(gate):
        await _assert_unverified(_source(tmp_path, _listing(a="One")))
