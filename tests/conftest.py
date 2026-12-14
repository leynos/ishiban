"""Register verified command doubles for tests that need ordinary CLI responses."""

import typing as typ

import pytest

if typ.TYPE_CHECKING:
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
