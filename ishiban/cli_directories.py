"""Cyclopts directory options for the local server."""

import dataclasses as dc
import pathlib
import typing as typ

from cyclopts import Parameter

from ishiban.xdg_paths import CONFIG_DIRECTORY_PARAMETER, STATE_DIRECTORY_PARAMETER

CACHE_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "Disposable cache directory. Default: $XDG_CACHE_HOME/ishiban, or "
        "~/.cache/ishiban when XDG_CACHE_HOME is unset or invalid."
    ),
)


class CacheFlags(typ.TypedDict, total=False):
    """Optional cache override for ``collect``, matching ``serve``."""

    cache_directory: typ.Annotated[pathlib.Path, CACHE_DIRECTORY_PARAMETER]


@Parameter(name="*")
@dc.dataclass(frozen=True, slots=True)
class ServeDirectories:
    """Flattened XDG state, config, and cache directory flags for ``serve``."""

    state_directory: typ.Annotated[pathlib.Path | None, STATE_DIRECTORY_PARAMETER] = (
        None
    )
    config_directory: typ.Annotated[pathlib.Path | None, CONFIG_DIRECTORY_PARAMETER] = (
        None
    )
    cache_directory: typ.Annotated[pathlib.Path | None, CACHE_DIRECTORY_PARAMETER] = (
        None
    )


def working_directory() -> pathlib.Path | None:
    """Return the process working directory, or None when it is unavailable.

    Returns
    -------
    pathlib.Path or None
        For example, None after another process removes the directory.
    """
    try:
        return pathlib.Path.cwd()
    except OSError:
        return None
