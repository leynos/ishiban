"""Verify GitHub App configuration parsing and fail-closed 0o600 PEM loading."""

import dataclasses as dc
import typing as typ
from unittest import mock

import cyclopts
import pytest
from joserfc.jwk import RSAKey

from ishiban import cli
from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubAppConfig,
    load_github_app_config,
    load_private_key,
)

if typ.TYPE_CHECKING:
    import pathlib


def _write_key(path: pathlib.Path, *, mode: int, private: bool = True) -> RSAKey:
    """Write an ephemeral RSA PEM key to ``path`` with the requested POSIX mode.

    Returns
    -------
    joserfc.jwk.RSAKey
        Generated key pair written to disk.
    """
    key = RSAKey.generate_key(2048)
    path.write_bytes(key.as_pem(private=private))
    path.chmod(mode)
    return key


def test_missing_config_and_env_returns_none(tmp_path: pathlib.Path) -> None:
    """Unconfigured GitHub App returns None so callers degrade cleanly."""
    assert load_github_app_config(tmp_path, environ={}) is None, (
        "Absent config.toml and env vars must return None."
    )


def test_loads_config_from_toml_with_defaults(tmp_path: pathlib.Path) -> None:
    """[github_app] in config.toml populates app_id and HTTPS default base URL."""
    (tmp_path / "config.toml").write_text(
        "[github_app]\napp_id = 6169224\n", encoding="utf-8"
    )
    config = load_github_app_config(tmp_path, environ={})
    assert config == GitHubAppConfig(
        app_id=6169224,
        api_base_url="https://api.github.com",
        installation_id=None,
        private_key_path=None,
    ), "TOML config must populate app_id and standard defaults."


def test_env_vars_override_toml_settings(tmp_path: pathlib.Path) -> None:
    """Explicit ISHIBAN_GITHUB_APP_* environment variables override config.toml."""
    (tmp_path / "config.toml").write_text(
        '[github_app]\napp_id = 100\napi_base_url = "https://api.github.com"\n',
        encoding="utf-8",
    )
    custom_key = tmp_path / "override.pem"
    config = load_github_app_config(
        tmp_path,
        environ={
            "ISHIBAN_GITHUB_APP_ID": "6169224",
            "ISHIBAN_GITHUB_APP_API_BASE_URL": "https://ghe.example.test/api/v3/",
            "ISHIBAN_GITHUB_APP_INSTALLATION_ID": "191712288",
            "ISHIBAN_GITHUB_APP_PRIVATE_KEY_PATH": str(custom_key),
        },
    )
    assert config == GitHubAppConfig(
        app_id=6169224,
        api_base_url="https://ghe.example.test/api/v3",
        installation_id=191712288,
        private_key_path=custom_key,
    ), "Environment overrides must take precedence and normalize trailing slash."


@pytest.mark.parametrize(
    "content",
    [
        '[github_app]\napp_id = 6169224\napi_base_url = "http://api.github.com"\n',
        '[github_app]\napp_id = 6169224\napi_base_url = "ftp://api.github.com"\n',
        '[github_app]\napp_id = 6169224\napi_base_url = "https://"\n',
        '[github_app]\napp_id = 6169224\napi_base_url = "not-a-url"\n',
        "[github_app]\napp_id = 0\n",
        "[github_app]\napp_id = -5\n",
        "[github_app]\napp_id = true\n",
        "[github_app]\napp_id = 6169224\ninstallation_id = 0\n",
        "not = [valid toml",
    ],
    ids=[
        "plaintext-http",
        "non-http-scheme",
        "missing-host",
        "bare-text",
        "zero-app-id",
        "negative-app-id",
        "bool-app-id",
        "zero-install",
        "bad-toml",
    ],
)
def test_invalid_config_toml_raises_auth_error(
    tmp_path: pathlib.Path, content: str
) -> None:
    """Non-HTTPS URLs, malformed TOML, or non-positive IDs raise auth errors."""
    (tmp_path / "config.toml").write_text(content, encoding="utf-8")
    with pytest.raises(GitHubAppAuthError):
        load_github_app_config(tmp_path, environ={})


@pytest.mark.parametrize("mode", [0o600, 0o400], ids=["0600", "0400"])
def test_private_key_loads_from_strict_default_pem(
    tmp_path: pathlib.Path, mode: int
) -> None:
    """Owner-only PEM files (0o600 or 0o400) load into a private RSAKey."""
    _write_key(tmp_path / "github-app.pem", mode=mode, private=True)
    config = GitHubAppConfig(app_id=6169224)

    loaded = load_private_key(config, config_directory=tmp_path, environ={})

    assert loaded.is_private is True, "Loaded key must be a private RSA key."


@pytest.mark.parametrize(
    "bad_mode", [0o640, 0o644, 0o755, 0o604], ids=["0640", "0644", "0755", "0604"]
)
def test_group_or_world_readable_pem_is_rejected_before_read(
    tmp_path: pathlib.Path, bad_mode: int
) -> None:
    """Any group or world permission bit causes fail-closed auth rejection."""
    pem_path = tmp_path / "github-app.pem"
    pem_path.write_text("NOT EVEN PARSED", encoding="utf-8")
    pem_path.chmod(bad_mode)
    config = GitHubAppConfig(app_id=6169224)

    with pytest.raises(GitHubAppAuthError) as exc_info:
        load_private_key(config, config_directory=tmp_path, environ={})

    assert "NOT EVEN PARSED" not in str(exc_info.value), (
        "Rejected key errors must never leak file contents."
    )


def test_symlink_to_loose_pem_is_rejected(tmp_path: pathlib.Path) -> None:
    """A symlink pointing at a 0o644 PEM file fails closed."""
    target = tmp_path / "real.pem"
    _write_key(target, mode=0o644, private=True)
    link = tmp_path / "github-app.pem"
    link.symlink_to(target)
    config = GitHubAppConfig(app_id=6169224)

    with pytest.raises(GitHubAppAuthError):
        load_private_key(config, config_directory=tmp_path, environ={})


def test_public_key_pem_is_rejected_at_load_time(tmp_path: pathlib.Path) -> None:
    """A 0o600 file containing a public RSA key is rejected upfront."""
    _write_key(tmp_path / "github-app.pem", mode=0o600, private=False)
    config = GitHubAppConfig(app_id=6169224)

    with pytest.raises(GitHubAppAuthError):
        load_private_key(config, config_directory=tmp_path, environ={})


def test_inline_env_private_key_loads_without_filesystem(
    tmp_path: pathlib.Path,
) -> None:
    """ISHIBAN_GITHUB_APP_PRIVATE_KEY supplies an RSAKey without disk files."""
    pem_text = RSAKey.generate_key(2048).as_pem(private=True).decode("ascii")
    config = GitHubAppConfig(app_id=6169224)

    loaded = load_private_key(
        config,
        config_directory=tmp_path,
        environ={"ISHIBAN_GITHUB_APP_PRIVATE_KEY": pem_text},
    )

    assert loaded.is_private is True, "Inline PEM must produce a private RSAKey."


@dc.dataclass(frozen=True, slots=True)
class _StartupFailureCase:
    """One invalid ``collect`` startup configuration and expected diagnostics."""

    config_toml: str | None
    pem_mode: int | None
    expected_tokens: tuple[str, ...]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _StartupFailureCase(None, None, ("config.toml", "--no-github")),
            id="missing-config",
        ),
        pytest.param(
            _StartupFailureCase(
                "[github_app]\napp_id = 6169224\n", 0o755, ("0755", "chmod 600")
            ),
            id="permissive-pem",
        ),
        pytest.param(
            _StartupFailureCase(
                "[github_app]\napp_id = 6169224\n",
                None,
                ("github-app.pem", "--no-github"),
            ),
            id="missing-pem",
        ),
        pytest.param(
            _StartupFailureCase(
                "app_id = 6169224\n", 0o600, ("[github_app]", "--no-github")
            ),
            id="top-level-app-id",
        ),
    ],
)
@pytest.mark.asyncio
async def test_collect_rejects_invalid_github_app_config_on_startup(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    case: _StartupFailureCase,
) -> None:
    """Running ``collect`` with GitHub enabled fails fast before touching Lody."""
    discover = mock.AsyncMock()
    monkeypatch.setattr(cli.LodySource, "discover", discover)
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    if case.config_toml is not None:
        (config_dir / "config.toml").write_text(case.config_toml, encoding="utf-8")
    if case.pem_mode is not None:
        _write_key(config_dir / "github-app.pem", mode=case.pem_mode, private=True)

    with pytest.raises(cyclopts.ValidationError) as exc_info:
        await cli.collect(
            directories=cli.CommandDirectories(
                state_directory=tmp_path / "state", config_directory=config_dir
            ),
            github=True,
        )

    message = str(exc_info.value)
    for token in case.expected_tokens:
        assert token in message, f"Expected remediation token {token!r} in error."
    assert discover.await_count == 0, (
        "Startup rejection must happen before contacting Lody."
    )
