"""``ishiban export`` writes a private, atomic feed from local state only."""

import asyncio
import json
import pathlib
import sqlite3
import stat
import typing as typ

import cyclopts
import pytest
from status_feed_support import RECENT_WRITE, options, session, workspace_snapshot
from storage_support import EventOptions, envelope, observed_session

from ishiban import cli
from ishiban.status_feed import build_status_feed, write_feed_files
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    import collections.abc as cabc


async def _seed_state(state: pathlib.Path, *, health: str = "following") -> None:
    """Create collector state holding one running session.

    The collector's own writes are replayed through the store, so the export
    reads exactly what ``ishiban collect`` leaves behind.
    """
    _create_state_directory(state)
    store = Store(cli.database_url(state), "w1")
    await store.initialize()
    try:
        generation = await store.begin_generation()
        await store.ingest(
            envelope(1, options=EventOptions(session=observed_session())),
            generation=generation,
        )
        await store.health(health, generation)
    finally:
        await store.close()


def _create_state_directory(state: pathlib.Path) -> None:
    """Create the private directory and identity that ``collect`` would save."""
    state.mkdir(mode=0o700)
    (state / "workspace.json").write_text(
        '{"workspaceId":"w1","selector":"leynos"}', encoding="utf-8"
    )


def _run_export(*arguments: str) -> None:
    """Dispatch ``ishiban export`` through Cyclopts, as a shell would."""
    cli.app(
        ["export", *arguments],
        exit_on_error=False,
        print_error=False,
        result_action="return_value",
    )


async def _exported_feed(state: pathlib.Path) -> dict[str, typ.Any]:
    """Export with default options and decode the resulting document.

    Returns
    -------
    dict[str, typing.Any]
        The parsed ``latest.json``.
    """
    await cli.export(state_directory=state)
    return _read_feed(state / "export")


def _read_feed(directory: pathlib.Path) -> dict[str, typ.Any]:
    """Decode the feed written to ``directory``.

    Returns
    -------
    dict[str, typing.Any]
        The parsed ``latest.json``.
    """
    return json.loads((directory / "latest.json").read_text(encoding="utf-8"))


def _mode(path: pathlib.Path) -> int:
    """Return only the permission bits of ``path``.

    Returns
    -------
    int
        The file mode without its type bits.
    """
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.asyncio
async def test_export_writes_private_feed_with_current_evidence(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A following collector's state exports as one owner-only JSON file."""
    state = tmp_path / "state"
    await _seed_state(state)
    feed = await _exported_feed(state)
    target = state / "export"
    assert sorted(path.name for path in target.iterdir()) == ["latest.json"], (
        "Only the feed, and no temporary file or page, may remain."
    )
    assert _mode(target) == 0o700, "The export directory is private."
    assert _mode(target / "latest.json") == 0o600, "The feed is owner-only."
    assert feed["workspaceSlug"] == "leynos", "The saved selector is published."
    assert feed["evidence"]["status"] == "current", feed["evidence"]["reason"]
    assert feed["evidence"]["lastJournalWriteAt"] is not None, (
        "The collector's last journal write supports the status."
    )
    assert [item["title"] for item in feed["sessions"]] == ["Compiler repair"], (
        "The observed session is exported."
    )
    assert feed["sessions"][0]["state"] == "running", "Activity is preserved."
    assert "current evidence" in capsys.readouterr().out, (
        "The command reports the evidence status it exported."
    )


@pytest.mark.asyncio
async def test_fresh_export_of_stopped_collector_reads_stale(
    tmp_path: pathlib.Path,
) -> None:
    """A new export time cannot make a stopped collector look current."""
    state = tmp_path / "state"
    await _seed_state(state, health="stopped")
    feed = await _exported_feed(state)
    assert feed["evidence"]["status"] == "stale", "Stopped collection is stale."
    assert feed["sessions"][0]["state"] == "running", (
        "Last-known activity is retained beside the stale warning."
    )


@pytest.mark.asyncio
async def test_fresh_export_of_silent_collector_reads_stale(
    tmp_path: pathlib.Path,
) -> None:
    """A collector killed while following is caught by its journal silence."""
    state = tmp_path / "state"
    await _seed_state(state)
    with sqlite3.connect(state / "observatory.sqlite3") as connection:
        connection.execute(
            "UPDATE source_events SET received_at = '2020-01-01T00:00:00.000+00:00'"
        )
    evidence = (await _exported_feed(state))["evidence"]
    assert evidence["status"] == "stale", "Journal silence must read as stale."
    assert "last wrote to the journal" in evidence["reason"], evidence["reason"]


@pytest.mark.asyncio
async def test_published_flags_select_page_directory_and_threshold(
    tmp_path: pathlib.Path,
) -> None:
    """Cyclopts flags reach the exporter, and a later run withdraws the page."""
    state = tmp_path / "state"
    target = tmp_path / "feed"
    await _seed_state(state)
    common = ("--state-directory", str(state), "--output-directory", str(target))
    await _in_thread(_run_export, *common, "--html", "--stale-after", "600")
    assert sorted(path.name for path in target.iterdir()) == [
        "index.html",
        "latest.json",
    ], "The page is written beside the feed."
    feed = _read_feed(target)
    assert feed["evidence"]["staleAfterSeconds"] == 600, "The threshold is applied."
    assert "Compiler repair" in (target / "index.html").read_text(encoding="utf-8"), (
        "The page renders the exported session."
    )
    assert _mode(target / "index.html") == 0o600, "The page is owner-only."
    await _in_thread(_run_export, *common)
    assert not (target / "index.html").exists(), (
        "A page from an earlier run must not outlive a JSON-only export."
    )


async def _in_thread(function: cabc.Callable[..., None], *arguments: str) -> None:
    """Run the synchronous Cyclopts entrypoint outside this test's event loop."""
    await asyncio.to_thread(function, *arguments)


def test_export_requires_collector_identity(tmp_path: pathlib.Path) -> None:
    """Without a collector run there is nothing truthful to export."""
    with pytest.raises(cyclopts.ValidationError, match="ishiban collect"):
        _run_export("--state-directory", str(tmp_path / "absent"))
    assert not (tmp_path / "absent").exists(), "A failed export creates no state."


def test_export_rejects_nonpositive_stale_threshold(tmp_path: pathlib.Path) -> None:
    """A zero threshold would mark every export stale, so it is refused."""
    with pytest.raises(cyclopts.ValidationError, match="--stale-after"):
        _run_export("--state-directory", str(tmp_path), "--stale-after", "0")


def test_failed_replacement_keeps_previous_feed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted write leaves the last complete feed and no debris."""
    feed = build_status_feed(workspace_snapshot(session()), RECENT_WRITE, options())
    write_feed_files(feed, tmp_path)
    previous = (tmp_path / "latest.json").read_bytes()

    def fail_replace(self: pathlib.Path, target: pathlib.Path) -> typ.NoReturn:
        """Simulate a filesystem failure at the rename.

        Raises
        ------
        OSError
            Always, in place of the rename.
        """
        raise OSError(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", fail_replace)
    with pytest.raises(OSError, match="latest"):
        write_feed_files(feed, tmp_path)
    assert (tmp_path / "latest.json").read_bytes() == previous, (
        "The previous complete feed must survive a failed write."
    )
    assert [path.name for path in tmp_path.iterdir()] == ["latest.json"], (
        "The temporary file must be removed after a failed write."
    )


@pytest.mark.asyncio
async def test_last_journal_write_tracks_collector_writes(
    tmp_path: pathlib.Path,
) -> None:
    """An empty journal has no heartbeat; each collector write advances it."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'journal.sqlite3'}", "w1")
    await store.initialize()
    try:
        assert await store.last_journal_write() is None, (
            "No heartbeat exists before the first journal row."
        )
        generation = await store.begin_generation()
        started = await store.last_journal_write()
        assert started is not None, "A generation start is a journal write."
        assert started.endswith("+00:00"), "The heartbeat is an explicit UTC time."
        await store.health("following", generation)
        latest = await store.last_journal_write()
        assert latest is not None, "Health writes keep the heartbeat present."
        assert latest >= started, "Periodic health advances the heartbeat."
    finally:
        await store.close()
