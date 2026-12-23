"""Load GitHub App settings and a permission-checked private RSA key.

``load_github_app_config`` reads ``config.toml`` and ``ISHIBAN_GITHUB_APP_*``
overrides; ``load_private_key`` accepts only an owner-only private PEM key.
``ishiban.github_transport`` builds clients from both, ``collector_defaults``
turns failures into ``collect`` guidance, and ``github_app_auth`` signs with the
key. All GitHub App modules raise the ``GitHubAppError`` family defined here.
"""

import dataclasses as dc
import os
import pathlib
import stat
import tomllib
import typing as typ
import urllib.parse

from joserfc.errors import JoseError
from joserfc.jwk import RSAKey

if typ.TYPE_CHECKING:
    import collections.abc as cabc

DEFAULT_API_BASE_URL = "https://api.github.com"
DEFAULT_PEM_FILENAME = "github-app.pem"
CONFIG_FILENAME = "config.toml"
MAX_PEM_BYTES = 65_536
DISALLOWED_PEM_MODE_MASK = stat.S_IRWXG | stat.S_IRWXO
_GITHUB_APP_TOML_KEYS = frozenset({
    "app_id",
    "api_base_url",
    "installation_id",
    "private_key_path",
})

ENV_APP_ID = "ISHIBAN_GITHUB_APP_ID"
ENV_API_BASE_URL = "ISHIBAN_GITHUB_APP_API_BASE_URL"
ENV_INSTALLATION_ID = "ISHIBAN_GITHUB_APP_INSTALLATION_ID"
ENV_PRIVATE_KEY_PATH = "ISHIBAN_GITHUB_APP_PRIVATE_KEY_PATH"
ENV_PRIVATE_KEY = "ISHIBAN_GITHUB_APP_PRIVATE_KEY"


class GitHubAppError(Exception):
    """Base failure for bounded GitHub App transport operations."""

    category: str = "http"


class GitHubAppAuthError(GitHubAppError):
    """Configuration, key-permission, JWT, or token authentication failure."""

    category: str = "auth"


class GitHubNotInstalledError(GitHubAppError):
    """Requested repository owner has no active GitHub App installation."""

    category: str = "not_installed"


class GitHubRateLimitError(GitHubAppError):
    """GitHub primary or secondary rate limit refused a request."""

    category: str = "rate_limited"

    def __init__(self, message: str, *, retry_after_seconds: int | None = None) -> None:
        """Record a redacted rate-limit error with optional retry delay."""
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class GitHubHTTPError(GitHubAppError):
    """Non-success HTTP status or transport failure from GitHub."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        """Record a redacted HTTP failure with optional status code."""
        super().__init__(message)
        self.status_code = status_code


@dc.dataclass(frozen=True, slots=True)
class GitHubAppConfig:
    """Non-secret configuration for the ``ishiban-observatory`` GitHub App."""

    app_id: int
    api_base_url: str = DEFAULT_API_BASE_URL
    installation_id: int | None = None
    private_key_path: pathlib.Path | None = None


def _parse_positive_int(value: object, label: str) -> int:
    """Validate a strict positive integer (rejecting booleans).

    Returns
    -------
    int
        Validated positive integer value.

    Raises
    ------
    GitHubAppAuthError
        If ``value`` is missing, boolean, non-numeric, or <= 0.
    """
    parsed = _numeric_id(value, label)
    if parsed <= 0:
        message = f"GitHub App {label} must be positive."
        raise GitHubAppAuthError(message)
    return parsed


def _numeric_id(value: object, label: str) -> int:
    """Parse an integer identifier while rejecting booleans and mixed text.

    Returns
    -------
    int
        Parsed identifier.

    Raises
    ------
    GitHubAppAuthError
        If the value is neither an integer nor a decimal string.
    """
    match value:
        case bool():
            msg = f"Invalid GitHub App {label}."
            raise GitHubAppAuthError(msg)
        case int() as parsed:
            pass
        case str() as text if text.strip().isdigit():
            try:
                parsed = int(text.strip())
            except ValueError as error:
                msg = f"Invalid GitHub App {label}."
                raise GitHubAppAuthError(msg) from error
        case _:
            msg = f"Invalid GitHub App {label}."
            raise GitHubAppAuthError(msg)
    return parsed


def _validate_https_base_url(raw_url: object) -> str:
    """Require an HTTPS API base URL with a non-empty host.

    Returns
    -------
    str
        Normalized HTTPS base URL without a trailing slash.

    Raises
    ------
    GitHubAppAuthError
        If the URL is not HTTPS or lacks a hostname.
    """
    cleaned = raw_url.strip().rstrip("/") if isinstance(raw_url, str) else ""
    if not cleaned:
        msg = "Invalid GitHub App API base URL."
        raise GitHubAppAuthError(msg)
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        port = parsed.port
    except ValueError as error:
        msg = "Invalid GitHub App API base URL."
        raise GitHubAppAuthError(msg) from error
    if (parsed.scheme, bool(parsed.hostname), port != 0) != ("https", True, True):
        msg = "GitHub App API base URL must use HTTPS with a hostname."
        raise GitHubAppAuthError(msg)
    return cleaned


def _read_toml_section(config_directory: pathlib.Path) -> dict[str, object]:
    """Read ``[github_app]`` or return empty when absent.

    Returns
    -------
    dict[str, object]
        App settings, or an empty mapping when the file is absent.

    Raises
    ------
    GitHubAppAuthError
        If ``config.toml`` is unreadable or malformed.
    """
    config_path = config_directory / CONFIG_FILENAME
    if not config_path.exists():
        return {}
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        message = "Unable to read GitHub App configuration file."
        raise GitHubAppAuthError(message) from error
    return _validate_toml_section(raw)


def _validate_toml_section(raw: dict[str, object]) -> dict[str, object]:
    """Require the GitHub App values to reside in their TOML table.

    Returns
    -------
    dict[str, object]
        Validated GitHub App table or an empty mapping when absent.

    Raises
    ------
    GitHubAppAuthError
        If settings are misplaced or the App section is not a table.
    """
    section = raw.get("github_app")
    if section is None:
        misplaced = _GITHUB_APP_TOML_KEYS.intersection(raw)
        if misplaced:
            message = (
                "GitHub App settings in config.toml must be placed under a "
                "[github_app] table."
            )
            raise GitHubAppAuthError(message)
        return {}
    if not isinstance(section, dict):
        message = "Invalid [github_app] configuration table."
        raise GitHubAppAuthError(message)
    return typ.cast("dict[str, object]", section)


def _optional_path(
    value: object, config_directory: pathlib.Path
) -> pathlib.Path | None:
    """Resolve an optional key path relative to ``config_directory``.

    Returns
    -------
    pathlib.Path or None
        Resolved key path, or ``None`` when unconfigured.
    """
    if value is None:
        return None
    candidate = _configured_key_path(value)
    return candidate if candidate.is_absolute() else config_directory / candidate


def _configured_key_path(value: object) -> pathlib.Path:
    """Parse a non-empty private-key path without expanding its contents.

    Returns
    -------
    pathlib.Path
        Path specified in App configuration.

    Raises
    ------
    GitHubAppAuthError
        If the value is not a valid non-empty path string.
    """
    text = value.strip() if isinstance(value, str) else ""
    if not text or "\x00" in text:
        message = "Invalid GitHub App private key path."
        raise GitHubAppAuthError(message)
    return pathlib.Path(text)


def load_github_app_config(
    config_directory: pathlib.Path,
    *,
    environ: cabc.Mapping[str, str],
) -> GitHubAppConfig | None:
    """Load and validate non-secret GitHub App settings.

    Returns
    -------
    GitHubAppConfig or None
        Validated non-secret App configuration, or ``None`` when unconfigured.

    Examples
    --------
    >>> load_github_app_config(pathlib.Path("/nonexistent"), environ={}) is None
    True
    """
    section = _read_toml_section(config_directory)
    raw_app_id = environ.get(ENV_APP_ID, section.get("app_id"))
    if raw_app_id is None:
        return None
    raw_url = environ.get(
        ENV_API_BASE_URL, section.get("api_base_url", DEFAULT_API_BASE_URL)
    )
    api_base_url = _validate_https_base_url(raw_url)
    raw_install = environ.get(ENV_INSTALLATION_ID, section.get("installation_id"))
    installation_id = (
        None
        if raw_install is None
        else _parse_positive_int(raw_install, "installation_id")
    )
    raw_key_path = environ.get(ENV_PRIVATE_KEY_PATH, section.get("private_key_path"))
    private_key_path = _optional_path(raw_key_path, config_directory)
    return GitHubAppConfig(
        app_id=_parse_positive_int(raw_app_id, "app_id"),
        api_base_url=api_base_url,
        installation_id=installation_id,
        private_key_path=private_key_path,
    )


def _import_private_rsa_key(pem_bytes: bytes) -> RSAKey:
    """Parse PEM bytes and require a private RSA key via ``joserfc``.

    Returns
    -------
    joserfc.jwk.RSAKey
        Validated private RSA key ready for RS256 signing.

    Raises
    ------
    GitHubAppAuthError
        If the bytes are oversized, malformed, non-RSA, or not a private key.
    """
    if not pem_bytes or len(pem_bytes) > MAX_PEM_BYTES:
        message = "GitHub App private key size is invalid."
        raise GitHubAppAuthError(message)
    try:
        key = RSAKey.import_key(pem_bytes)
    except (JoseError, ValueError, TypeError) as error:
        message = "Invalid GitHub App RSA private key."
        raise GitHubAppAuthError(message) from error
    if not key.is_private:
        message = "GitHub App key must be a private RSA key."
        raise GitHubAppAuthError(message)
    return key


def _read_strict_pem_file(path: pathlib.Path) -> bytes:
    """Verify POSIX mode ``<= 0o600`` on a regular file before reading PEM bytes.

    Returns
    -------
    bytes
        Raw PEM file bytes read only after permission verification succeeds.

    Raises
    ------
    GitHubAppAuthError
        If the file is missing, non-regular, unreadable, or not owner-only.
    """
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            _validate_pem_file_stat(os.fstat(handle.fileno()))
            data = handle.read(MAX_PEM_BYTES + 1)
    except OSError as error:
        message = "GitHub App private key file is unavailable."
        raise GitHubAppAuthError(message) from error
    if len(data) > MAX_PEM_BYTES:
        message = "GitHub App private key file exceeds size bound."
        raise GitHubAppAuthError(message)
    return data


def _validate_pem_file_stat(file_stat: os.stat_result) -> None:
    """Reject non-regular, permissive, or oversized key files before reading.

    Raises
    ------
    GitHubAppAuthError
        If the key file is unsafe to read.
    """
    if not stat.S_ISREG(file_stat.st_mode):
        msg = "GitHub App private key path must be a regular file."
        raise GitHubAppAuthError(msg)
    if file_stat.st_mode & DISALLOWED_PEM_MODE_MASK:
        mode = stat.S_IMODE(file_stat.st_mode)
        msg = f"GitHub App private key permissions ({mode:04o}) must not exceed 0600."
        raise GitHubAppAuthError(msg)
    if file_stat.st_size > MAX_PEM_BYTES:
        msg = "GitHub App private key file exceeds its size bound."
        raise GitHubAppAuthError(msg)


def load_private_key(
    config: GitHubAppConfig,
    *,
    config_directory: pathlib.Path,
    environ: cabc.Mapping[str, str],
) -> RSAKey:
    """Load and validate the GitHub App RSA private key (mode ``<= 0o600``).

    Returns
    -------
    joserfc.jwk.RSAKey
        Validated private RSA key ready for RS256 App JWT signing.

    Examples
    --------
    >>> from joserfc.jwk import RSAKey
    >>> pem = RSAKey.generate_key(2048).as_pem(private=True).decode("ascii")
    >>> cfg, env = GitHubAppConfig(6169224), {"ISHIBAN_GITHUB_APP_PRIVATE_KEY": pem}
    >>> load_private_key(cfg, config_directory=pathlib.Path(), environ=env).is_private
    True
    """
    inline = environ.get(ENV_PRIVATE_KEY)
    if inline is not None and inline.strip():
        return _import_private_rsa_key(inline.encode("utf-8"))
    key_path = config.private_key_path or (config_directory / DEFAULT_PEM_FILENAME)
    return _import_private_rsa_key(_read_strict_pem_file(key_path))
