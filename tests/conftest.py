"""Register shared fixtures for commands, state directories and diagnostics.

``cmd_mox`` supplies verified command doubles for ordinary CLI responses. The
diagnostics bridge copies Femtologging records into ``caplog`` and drains the
queue before each read, so no test needs a flush or a delay.
"""

import contextlib
import logging
import signal
import typing as typ

import pytest
from diagnostic_drain import drain

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

pytest_plugins = ("cmd_mox.pytest_plugin",)


@pytest.fixture(autouse=True)
def isolated_xdg_state_home(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> pathlib.Path:
    """Keep every default CLI state and config directory inside ``tmp_path``.

    Returns
    -------
    pathlib.Path
        The XDG state root that default-state resolution must use.
    """
    state_home = tmp_path / "xdg-state"
    config_home = tmp_path / "xdg-config"
    cache_home = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    for key in (
        "ISHIBAN_GITHUB_APP_ID",
        "ISHIBAN_GITHUB_APP_API_BASE_URL",
        "ISHIBAN_GITHUB_APP_INSTALLATION_ID",
        "ISHIBAN_GITHUB_APP_PRIVATE_KEY_PATH",
        "ISHIBAN_GITHUB_APP_PRIVATE_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    return state_home


@pytest.fixture
def default_interrupt() -> cabc.Iterator[None]:
    """Undo an ignored SIGINT, which a shell gives to background jobs.

    A child inherits an ignored signal, and Ishiban leaves it ignored.

    Yields
    ------
    None
        Control while a child started now has the default action.
    """
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


@pytest.fixture(autouse=True)
def _bridge_ishiban_diagnostics(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> cabc.Iterator[None]:
    """Install a fresh diagnostics bridge for each test.

    Yields
    ------
    None
        Control returns with the capture bridge installed.
    """
    with capture_diagnostics(caplog, monkeypatch):
        yield


@contextlib.contextmanager
def capture_diagnostics(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> cabc.Iterator[None]:
    """Route Ishiban's Femtologging records into pytest's ``caplog``.

    Ishiban emits operator diagnostics through Femtologging, whose registry is
    separate from the standard library, so ``caplog`` cannot see them on its
    own. Three pieces make ordinary ``caplog`` assertions work:

    - A ``StdlibHandlerAdapter`` wrapping ``caplog.handler`` delivers each
      record as a real ``LogRecord`` on the shared dispatch worker.
    - Every read of ``caplog.records``, ``caplog.text`` or
      ``caplog.get_records`` first drains that worker, so an assertion cannot
      run before its record arrives. ``messages`` and ``record_tuples`` read
      ``records``. A worker that never drains fails the test, because an
      incomplete capture could satisfy an assertion that expects no record.
    - ``caplog.at_level`` and ``caplog.set_level`` set a standard-library
      logger level, which does not govern a Femtologging logger. The fixture
      wraps both so they also set the matching Femtologging loggers, so a test
      that narrows capture to a level and owner keeps that meaning.

    Yields
    ------
    None
        Control returns to the test with the bridge installed.
    """
    from ishiban import diagnostics  # imported late so collection stays light.

    root = diagnostics.get_logger("root")
    adapter = diagnostics.femtologging.StdlibHandlerAdapter(caplog.handler)
    root.add_handler(adapter)
    diagnostics.configure_levels()

    original_at_level = caplog.at_level
    original_set_level = caplog.set_level
    original_clear = caplog.clear
    _drain_before_reads(monkeypatch)

    @contextlib.contextmanager
    def at_level(level: int | str, logger: str | None = None) -> cabc.Iterator[None]:
        """Narrow both the standard-library and Femtologging logger levels.

        Yields
        ------
        None
            Control returns to the block with the narrowed levels applied.
        """
        previous = _set_femto_levels(level, logger)
        try:
            with original_at_level(level, logger):
                yield
        finally:
            # Delivery is asynchronous, so drain before the test reads records.
            drain(root.flush_handlers)
            for name, prior in previous.items():
                diagnostics.get_logger(name).set_level(prior)

    def set_level(level: int | str, logger: str | None = None) -> None:
        """Set both levels; teardown restores the owned level policy."""
        _set_femto_levels(level, logger)
        original_set_level(level, logger)

    def clear() -> None:
        """Drain in-flight records, then forget the captured ones."""
        drain(root.flush_handlers)
        original_clear()

    # ``at_level`` and ``clear`` are bound methods; rebind them on the instance
    # so the level bridge and pre-clear drain apply to the fixture the test uses.
    # Instance rebinding keeps the standard fixture's own signature, which a
    # plain assignment cannot satisfy under both ruff and ty.
    caplog.__dict__["at_level"] = at_level
    caplog.__dict__["set_level"] = set_level
    caplog.__dict__["clear"] = clear
    try:
        yield
    finally:
        try:
            drain(root.flush_handlers)
        finally:
            root.remove_handler(adapter)
            diagnostics.configure_levels()


def _drain_before_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every ``caplog`` read wait for queued records, for one test."""
    for name in ("records", "text"):
        read = getattr(pytest.LogCaptureFixture, name).fget
        monkeypatch.setattr(pytest.LogCaptureFixture, name, property(_drained(read)))
    monkeypatch.setattr(
        pytest.LogCaptureFixture,
        "get_records",
        _drained(pytest.LogCaptureFixture.get_records),
    )


def _drained[**Arguments, Captured](
    read: cabc.Callable[typ.Concatenate[pytest.LogCaptureFixture, Arguments], Captured],
) -> cabc.Callable[typ.Concatenate[pytest.LogCaptureFixture, Arguments], Captured]:
    """Wrap one ``caplog`` read so that it waits for queued records.

    Returns
    -------
    collections.abc.Callable
        The same read, after the dispatch worker is drained.
    """
    from ishiban import diagnostics

    def _read(
        capture: pytest.LogCaptureFixture,
        *args: Arguments.args,
        **kwargs: Arguments.kwargs,
    ) -> Captured:
        """Flush, then read the captured value.

        Returns
        -------
        Captured
            Whatever the original property returns.
        """
        drain(diagnostics.get_logger("root").flush_handlers)
        return read(capture, *args, **kwargs)

    return _read


def _set_femto_levels(level: int | str, logger: str | None) -> dict[str, str]:
    """Set one governed logger, or all of them, to a capture level.

    Returns
    -------
    dict of str to str
        The previous level of each logger that changed.
    """
    from ishiban import diagnostics

    known = diagnostics.known_logger_names()
    names = [name for name in known if logger in {None, name}]
    previous = {name: diagnostics.get_logger(name).level for name in names}
    for name in names:
        diagnostics.get_logger(name).set_level(_femto_level(level))
    return previous


def _femto_level(level: int | str) -> str:
    """Translate a standard-library level to a Femtologging level name.

    Returns
    -------
    str
        The Femtologging level name, such as ``WARNING`` or ``DEBUG``.
    """
    if isinstance(level, str):
        return level.upper()
    return logging.getLevelName(level)
