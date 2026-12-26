"""Prove the Femtologging boundary's ownership, levels and handler lifecycle."""

import logging
import time
import typing as typ

import pytest

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import pathlib

    import cmd_mox

COLLECTOR = "ishiban.collector"


def test_governed_logger_set_is_collector_only() -> None:
    """The boundary governs the collector-exclusive loggers and nothing shared."""
    governed = set(diagnostics.known_logger_names())

    adopted = {
        COLLECTOR,
        "ishiban.stale_active_reconciler",
        "ishiban.stale_active_scheduler",
        "ishiban.background_tasks",
    }
    assert adopted <= governed, "Collector-only loggers are all adopted."
    assert "ishiban.github_pr" not in governed, (
        "A logger shared with serve stays on the standard library until it is "
        "configured consistently for both processes."
    )
    assert "ishiban.cached_lody_reads" not in governed, (
        "Serve-only loggers are not part of the collector adoption."
    )


def test_configure_levels_preserves_collector_info_override() -> None:
    """The documented collector INFO override survives adoption."""
    diagnostics.configure_levels()

    assert diagnostics.get_logger(COLLECTOR).level == "INFO", (
        "The collector's summary is visible at INFO."
    )
    # Femtologging renders the WARNING level as ``WARN``.
    assert diagnostics.get_logger("ishiban.background_tasks").level == "WARN", (
        "Background diagnostics stay at the WARNING floor."
    )


def test_configure_levels_leaves_third_party_loggers_alone() -> None:
    """Standard-library loggers such as Uvicorn's are never configured here."""
    uvicorn_logger = logging.getLogger("uvicorn.error")
    before = uvicorn_logger.level

    diagnostics.configure_levels()

    assert uvicorn_logger.level == before, (
        "Femtologging configuration must not touch third-party stdlib loggers."
    )


def test_installed_handler_reports_closed_after_shutdown() -> None:
    """The owning boundary can install a handler and close it idempotently."""
    handler = diagnostics.install_stderr_handler()
    try:
        diagnostics.shut_down(handler)
        # A closed handler rejects a second flush, which proves ``shut_down``
        # actually closed it rather than only detaching it.
        assert handler.flush() is False, (
            "Shutdown must close the handler, not merely detach it."
        )
    finally:
        # ``remove_handler`` already ran inside ``shut_down``; a second removal
        # is harmless and keeps the cleanup explicit.
        diagnostics.get_logger("root").remove_handler(handler)


def test_at_level_bridge_narrows_femtologging_capture(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A narrowed capture level governs emitted Femtologging records."""
    collector = diagnostics.get_logger(COLLECTOR)
    with caplog.at_level(logging.WARNING, logger=COLLECTOR):
        assert collector.warning("boundary warning") is not None, (
            "The WARNING record is at the narrowed level, so it is emitted."
        )
        assert collector.info("boundary info") is None, (
            "The INFO record is below the narrowed WARNING level."
        )
    diagnostics.get_logger("root").flush_handlers()
    messages = [record.getMessage() for record in caplog.records]
    assert messages == ["boundary warning"], (
        "Only the record at or above the narrowed level is captured once."
    )


def test_at_level_bridge_restores_levels_after_the_block(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The capture level restores the boundary's own collector level."""
    with caplog.at_level(logging.ERROR, logger=COLLECTOR):
        assert diagnostics.get_logger(COLLECTOR).level == "ERROR", (
            "Inside the block the bridge lowers the collector to ERROR."
        )
    assert diagnostics.get_logger(COLLECTOR).level == "INFO", (
        "The collector returns to its INFO override after the block."
    )


@pytest.mark.asyncio
async def test_collect_owns_handler_installation_and_shutdown(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: cmd_mox.CmdMox,
) -> None:
    """The collect command installs the handler and shuts it down on exit."""
    from unittest import mock

    from ishiban import cli
    from ishiban.collector import Collector

    cmd_mox.mock("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(stdout='{"ok":true,"workspaceId":"w1","sessions":[]}')
    order: list[str] = []
    real_install = diagnostics.install_stderr_handler
    real_shut_down = diagnostics.shut_down

    def install() -> object:
        """Record the install step, then delegate to the real one.

        Returns
        -------
        object
            Whatever the real installer returns.
        """
        order.append("install")
        return real_install()

    def shut_down(handler: object) -> None:
        """Record the shutdown step, then delegate to the real one."""
        order.append("shut_down")
        real_shut_down(handler)

    monkeypatch.setattr(diagnostics, "install_stderr_handler", install)
    monkeypatch.setattr(diagnostics, "shut_down", shut_down)
    monkeypatch.setattr(Collector, "run", mock.AsyncMock(return_value=None))

    await cli.collect(
        directories=cli.CommandDirectories(state_directory=tmp_path / "state"),
        github=False,
    )

    assert order == ["install", "shut_down"], (
        "The collect command installs the handler once and shuts it down after "
        "the collector finishes."
    )


def test_level_block_delivers_records_before_returning(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow delivery worker cannot hide a record from the next assertion."""
    handle = caplog.handler.handle

    def slowly(record: logging.LogRecord) -> bool | logging.LogRecord:
        """Delay delivery long enough to lose an undrained record.

        Returns
        -------
        bool or logging.LogRecord
            The wrapped handler's result.
        """
        time.sleep(0.05)
        return handle(record)

    monkeypatch.setattr(caplog.handler, "handle", slowly)
    name = "ishiban.activity_enrichment"
    with caplog.at_level(logging.INFO, logger=name):
        diagnostics.get_logger(name).info("probe")
    assert caplog.messages == ["probe"], "Drain the worker when the block ends."
