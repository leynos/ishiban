"""Fail-closed GitHub App configuration and RSA private-key loading.

For example, ``load_github_app_config(config_dir, environ=os.environ)`` reads
``[github_app]`` from ``config.toml`` with environment overrides, and
``load_private_key`` validates ``0o600`` PEM permissions before importing a
private :class:`joserfc.jwk.RSAKey`.
"""

import dataclasses as dc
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
_GITHUB_APP_TOML_KEYS: frozenset[str] = frozenset({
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

    category: str = "http"

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        """Record a redacted HTTP failure with optional status code."""
        super().__init__(message)
        self.status_code = status_code


@dc.dataclass(frozen=True, slots=True)
class GitHubAppConfig:
    """Non-secret configuration for the ``ishiban-observatory`` GitHub App.

    Examples
    --------
    >>> GitHubAppConfig(app_id=6169224).api_base_url
    'https://api.github.com'
    """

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
    match value:
        case bool():
            message = f"Invalid GitHub App {label}."
            raise GitHubAppAuthError(message)
        case int() as parsed:
            pass
        case str() as text if text.strip().isdigit():
            parsed = int(text.strip())
        case _:
            message = f"Invalid GitHub App {label}."
            raise GitHubAppAuthError(message)
    if parsed <= 0:
        message = f"GitHub App {label} must be positive."
        raise GitHubAppAuthError(message)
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
    if not isinstance(raw_url, str) or not raw_url.strip():
        message = "Invalid GitHub App API base URL."
        raise GitHubAppAuthError(message)
    cleaned = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        message = "GitHub App API base URL must use HTTPS with a hostname."
        raise GitHubAppAuthError(message)
    return cleaned


def _read_toml_section(config_directory: pathlib.Path) -> dict[str, object]:
    """Read ``[github_app]`` from ``config.toml`` if present.

    Returns
    -------
    dict[str, object]
        Mapping of ``[github_app]`` keys, or empty when absent.

    Raises
    ------
    GitHubAppAuthError
        If ``config.toml`` cannot be read or contains invalid TOML.
    """
    config_path = config_directory / CONFIG_FILENAME
    if not config_path.exists():
        return {}
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        message = "Unable to read GitHub App configuration file."
        raise GitHubAppAuthError(message) from error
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
    return section


def _optional_path(
    value: object, config_directory: pathlib.Path
) -> pathlib.Path | None:
    """Resolve an optional configured key path relative to ``config_directory``.

    Returns
    -------
    pathlib.Path or None
        Resolved key path, or ``None`` when unconfigured.

    Raises
    ------
    GitHubAppAuthError
        If ``value`` is neither ``None`` nor a non-empty string.
    """
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        message = "Invalid GitHub App private key path."
        raise GitHubAppAuthError(message)
    candidate = pathlib.Path(value.strip())
    return candidate if candidate.is_absolute() else config_directory / candidate


def load_github_app_config(
    config_directory: pathlib.Path,
    *,
    environ: cabc.Mapping[str, str],
) -> GitHubAppConfig | None:
    """Load and validate non-secret GitHub App settings.

    Returns ``None`` when neither ``[github_app]`` nor ``ISHIBAN_GITHUB_APP_ID``
    is configured so callers can degrade cleanly without raising on startup.

    Returns
    -------
    GitHubAppConfig or None
        Validated non-secret App configuration, or ``None`` when unconfigured.

    Notes
    -----
    Malformed TOML, non-positive identifiers, or non-HTTPS URLs raise
    :class:`GitHubAppAuthError` through the validation helpers.

    Examples
    --------
    >>> load_github_app_config(pathlib.Path("/nonexistent"), environ={}) is None
    True
    """
    section = _read_toml_section(config_directory)
    raw_app_id = environ.get(ENV_APP_ID, section.get("app_id"))
    if raw_app_id is None:
        return None
    app_id = _parse_positive_int(raw_app_id, "app_id")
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
        app_id=app_id,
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
        If the file is missing, non-regular, unreadable, or accessible to
        group/others.
    """
    try:
        file_stat = path.stat(follow_symlinks=True)
    except OSError as error:
        message = "GitHub App private key file is unavailable."
        raise GitHubAppAuthError(message) from error
    if not stat.S_ISREG(file_stat.st_mode):
        message = "GitHub App private key path must be a regular file."
        raise GitHubAppAuthError(message)
    if file_stat.st_mode & DISALLOWED_PEM_MODE_MASK:
        mode = stat.S_IMODE(file_stat.st_mode)
        message = (
            f"GitHub App private key permissions ({mode:04o}) must not exceed 0600."
        )
        raise GitHubAppAuthError(message)
    if file_stat.st_size > MAX_PEM_BYTES:
        message = "GitHub App private key file exceeds its size bound."
        raise GitHubAppAuthError(message)
    try:
        return path.read_bytes()
    except OSError as error:
        message = "GitHub App private key file could not be read."
        raise GitHubAppAuthError(message) from error


def load_private_key(
    config: GitHubAppConfig,
    *,
    config_directory: pathlib.Path,
    environ: cabc.Mapping[str, str],
) -> RSAKey:
    """Load and validate the GitHub App RSA private key.

    ``ISHIBAN_GITHUB_APP_PRIVATE_KEY`` takes precedence over filesystem loading;
    otherwise Ishiban enforces mode ``<= 0o600`` on ``config.private_key_path``
    or ``<config_directory>/github-app.pem`` before reading a single byte.

    Returns
    -------
    joserfc.jwk.RSAKey
        Validated private RSA key ready for RS256 App JWT signing.

    Notes
    -----
    Missing, overly permissive, malformed, or public keys raise
    :class:`GitHubAppAuthError` through the PEM reader and key parser.

    Examples
    --------
    >>> from joserfc.jwk import RSAKey
    >>> pem = RSAKey.generate_key(2048).as_pem(private=True).decode("ascii")
    >>> load_private_key(
    ...     GitHubAppConfig(app_id=6169224),
    ...     config_directory=pathlib.Path("/nonexistent"),
    ...     environ={"ISHIBAN_GITHUB_APP_PRIVATE_KEY": pem},
    ... ).is_private
    True
    """
    inline = environ.get(ENV_PRIVATE_KEY)
    if inline is not None and inline.strip():
        return _import_private_rsa_key(inline.encode("utf-8"))
    key_path = (
        config.private_key_path
        if config.private_key_path is not None
        else config_directory / DEFAULT_PEM_FILENAME
    )
    pem_bytes = _read_strict_pem_file(key_path)
    return _import_private_rsa_key(pem_bytes)
