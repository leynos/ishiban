"""Cyclopts directory options shared by the collector and local server."""

import dataclasses as dc
import pathlib
import typing as typ

from cyclopts import Parameter

# The omission marker lets Cyclopts distinguish an explicit override from the
# resolved default; the display shows the stated default instead of ``None``.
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
        "Configuration directory. Default: $XDG_CONFIG_HOME/ishiban, or "
        "~/.config/ishiban when XDG_CONFIG_HOME is unset or invalid."
    ),
)
CACHE_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "Disposable cache directory. Default: $XDG_CACHE_HOME/ishiban, or "
        "~/.cache/ishiban when XDG_CACHE_HOME is unset or invalid."
    ),
)


class ObservationFlags(typ.TypedDict, total=False):
    """Optional arguments consumed by the collector composition root."""

    poll_only: bool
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
        The current directory, or None when it cannot be read.
    """
    try:
        return pathlib.Path.cwd()
    except OSError:
        return None
