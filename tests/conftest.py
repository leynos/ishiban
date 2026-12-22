"""Register verified command doubles for tests that need ordinary CLI responses."""

import contextlib
import logging
import typing as typ

import pytest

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


@pytest.fixture(autouse=True)
def _bridge_ishiban_diagnostics(
    caplog: pytest.LogCaptureFixture,
) -> cabc.Iterator[None]:
    """Route Ishiban's Femtologging records into pytest's ``caplog``.

    Ishiban emits operator diagnostics through Femtologging, whose registry is
    separate from the standard library, so ``caplog`` cannot see them on its
    own. Two pieces make the existing assertions work unchanged:

    - A ``StdlibHandlerAdapter`` wrapping ``caplog.handler`` delivers each
      record as a real ``LogRecord`` on the shared dispatch worker; an explicit
      ``flush_handlers`` after the test drains the queue before ``caplog`` is
      read.
    - ``caplog.at_level`` sets a standard-library logger level, which does not
      govern a Femtologging logger. The fixture wraps it so it also sets the
      matching Femtologging loggers, so a test that narrows capture to a level
      and owner keeps that meaning.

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
    original_clear = caplog.clear

    @contextlib.contextmanager
    def at_level(level: int | str, logger: str | None = None) -> cabc.Iterator[None]:
        """Narrow both the standard-library and Femtologging logger levels.

        Yields
        ------
        None
            Control returns to the block with the narrowed levels applied.
        """
        captured = diagnostics.known_logger_names() if logger is None else (logger,)
        previous = {
            name: diagnostics.get_logger(name).level
            for name in captured
            if name in diagnostics.known_logger_names()
        }
        femto_level = _femto_level(level)
        for name in previous:
            diagnostics.get_logger(name).set_level(femto_level)
        try:
            with original_at_level(level, logger):
                yield
        finally:
            # Delivery is asynchronous, so drain before the test reads records.
            for name in previous:
                diagnostics.get_logger(name).flush_handlers()
            root.flush_handlers()
            for name, prior in previous.items():
                diagnostics.get_logger(name).set_level(prior)

    def clear() -> None:
        """Drain in-flight records, then forget the captured ones."""
        root.flush_handlers()
        original_clear()

    # ``at_level`` and ``clear`` are bound methods; rebind them on the instance
    # so the level bridge and pre-clear drain apply to the fixture the test uses.
    # Instance rebinding keeps the standard fixture's own signature, which a
    # plain assignment cannot satisfy under both ruff and ty.
    caplog.__dict__["at_level"] = at_level
    caplog.__dict__["clear"] = clear
    try:
        yield
    finally:
        root.flush_handlers()
        root.remove_handler(adapter)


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
