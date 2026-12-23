"""Strict XDG Base Directory Specification path resolution without side effects.

For example, ``select_config_directory(None, environ=os.environ,
command_chain=("collect",))`` returns ``$XDG_CONFIG_HOME/ishiban`` when valid
or ``~/.config/ishiban`` otherwise without creating directories on disk.
"""

import dataclasses as dc
import pathlib
import typing as typ

import cyclopts
from cyclopts import Parameter

if typ.TYPE_CHECKING:
    import collections.abc as cabc

APPLICATION_DIRECTORY = "ishiban"
XDG_STATE_HOME = "XDG_STATE_HOME"
XDG_CONFIG_HOME = "XDG_CONFIG_HOME"
XDG_CACHE_HOME = "XDG_CACHE_HOME"


class DirectorySelector(typ.Protocol):
    """Callable contract shared by XDG state, config, and cache selectors."""

    def __call__(
        self,
        explicit: pathlib.Path | None,
        *,
        environ: cabc.Mapping[str, str],
        command_chain: cabc.Sequence[str],
        home: cabc.Callable[[], pathlib.Path] = pathlib.Path.home,
    ) -> pathlib.Path:
        """Resolve an XDG directory without touching the filesystem."""
        ...


@dc.dataclass(frozen=True, slots=True)
class XdgDirectorySpec:
    """Describe one XDG root's variable, home fallback, and CLI override flag.

    Examples
    --------
    >>> XdgDirectorySpec("XDG_CONFIG_HOME", (".config",), "--config-directory").env_var
    'XDG_CONFIG_HOME'
    """

    env_var: str
    fallback_parts: tuple[str, ...]
    flag_name: str
    label: str = "directory"


STATE_SPEC = XdgDirectorySpec(
    env_var=XDG_STATE_HOME,
    fallback_parts=(".local", "state"),
    flag_name="--state-directory",
    label="state directory",
)
CONFIG_SPEC = XdgDirectorySpec(
    env_var=XDG_CONFIG_HOME,
    fallback_parts=(".config",),
    flag_name="--config-directory",
    label="config directory",
)
CACHE_SPEC = XdgDirectorySpec(
    env_var=XDG_CACHE_HOME,
    fallback_parts=(".cache",),
    flag_name="--cache-directory",
    label="cache directory",
)


def _unresolvable_message(spec: XdgDirectorySpec) -> str:
    """Build the Cyclopts remedy naming the XDG variable and CLI override.

    Returns
    -------
    str
        Actionable error message for an unusable environment.
    """
    return (
        f"Cannot resolve the default {spec.label}. Set an absolute "
        f"{spec.env_var}, set a non-empty absolute HOME, or pass "
        f"a separate {spec.flag_name}."
    )


def _home_directory(
    environ: cabc.Mapping[str, str],
    spec: XdgDirectorySpec,
    command_chain: cabc.Sequence[str],
    home: cabc.Callable[[], pathlib.Path],
) -> pathlib.Path:
    """Return an absolute home directory or reject an unusable environment.

    Returns
    -------
    pathlib.Path
        Resolved absolute home directory.

    Raises
    ------
    cyclopts.ValidationError
        If ``HOME`` is empty, relative, or unavailable from ``home``.
    """
    configured = environ.get("HOME")
    if configured is None:
        try:
            home_directory = home()
        except RuntimeError as error:
            raise cyclopts.ValidationError(
                exception_message=_unresolvable_message(spec),
                command_chain=command_chain,
            ) from error
    else:
        home_directory = pathlib.Path(configured)
    if not home_directory.is_absolute():
        raise cyclopts.ValidationError(
            exception_message=_unresolvable_message(spec),
            command_chain=command_chain,
        )
    return home_directory


def default_xdg_directory(
    spec: XdgDirectorySpec,
    environ: cabc.Mapping[str, str],
    *,
    command_chain: cabc.Sequence[str],
    home: cabc.Callable[[], pathlib.Path] = pathlib.Path.home,
) -> pathlib.Path:
    """Resolve one per-user XDG directory without touching the filesystem.

    A non-empty absolute XDG variable wins; unset, empty, and relative values
    fall back under ``HOME``. Neither ``~`` nor nested variables are expanded.

    Returns
    -------
    pathlib.Path
        Absolute application directory independent of the working directory.

    Examples
    --------
    >>> default_xdg_directory(
    ...     CONFIG_SPEC, {"XDG_CONFIG_HOME": "/srv/cfg"}, command_chain=("serve",)
    ... )
    PosixPath('/srv/cfg/ishiban')
    """
    configured = environ.get(spec.env_var)
    if configured:
        root = pathlib.Path(configured)
        if root.is_absolute():
            return root / APPLICATION_DIRECTORY
    home_directory = _home_directory(environ, spec, command_chain, home)
    return home_directory.joinpath(*spec.fallback_parts, APPLICATION_DIRECTORY)


def _make_selector(spec: XdgDirectorySpec, name: str) -> DirectorySelector:
    """Bind one XDG specification to the shared override-and-fallback policy.

    Returns
    -------
    DirectorySelector
        Callable with the same explicit-override contract for one XDG root.

    Examples
    --------
    >>> selector = _make_selector(CONFIG_SPEC, "select_config_directory")
    >>> selector(
    ...     None, environ={"XDG_CONFIG_HOME": "/srv/cfg"}, command_chain=("serve",)
    ... )
    PosixPath('/srv/cfg/ishiban')
    """

    def select(
        explicit: pathlib.Path | None,
        *,
        environ: cabc.Mapping[str, str],
        command_chain: cabc.Sequence[str],
        home: cabc.Callable[[], pathlib.Path] = pathlib.Path.home,
    ) -> pathlib.Path:
        """Return the explicit path or resolve the selected XDG directory.

        Returns
        -------
        pathlib.Path
            Unchanged override or absolute application directory.
        """
        if explicit is not None:
            return explicit
        return default_xdg_directory(
            spec, environ, command_chain=command_chain, home=home
        )

    select.__name__ = name
    return select


select_state_directory = _make_selector(STATE_SPEC, "select_state_directory")
select_config_directory = _make_selector(CONFIG_SPEC, "select_config_directory")
select_cache_directory = _make_selector(CACHE_SPEC, "select_cache_directory")

STATE_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "Private state directory. Default: $XDG_STATE_HOME/ishiban, or "
        "~/.local/state/ishiban when XDG_STATE_HOME is unset or invalid."
    ),
)
CONFIG_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "GitHub App configuration directory. Default: "
        "$XDG_CONFIG_HOME/ishiban, or ~/.config/ishiban when unset or invalid."
    ),
)


def resolve_config_path(
    explicit: pathlib.Path | None, *, environ: cabc.Mapping[str, str]
) -> pathlib.Path:
    """Resolve the config directory, translating CLI errors into ``ValueError``.

    Returns
    -------
    pathlib.Path
        Explicit override or resolved absolute configuration directory.

    Raises
    ------
    ValueError
        If the configuration directory cannot be resolved from ``environ``.
    """
    try:
        return select_config_directory(
            explicit, environ=environ, command_chain=("github",)
        )
    except cyclopts.ValidationError as error:
        message = "GitHub App configuration directory could not be resolved."
        raise ValueError(message) from error
