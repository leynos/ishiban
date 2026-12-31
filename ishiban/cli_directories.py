"""Cyclopts directory options for the local server."""

import dataclasses as dc
import pathlib
import typing as typ

from cyclopts import Parameter, validators

from ishiban.xdg_paths import CONFIG_DIRECTORY_PARAMETER, STATE_DIRECTORY_PARAMETER

CACHE_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "Disposable cache directory. Default: $XDG_CACHE_HOME/ishiban, or "
        "~/.cache/ishiban when XDG_CACHE_HOME is unset or invalid."
    ),
)


type OptionalLimit = typ.Annotated[
    int,
    Parameter(
        validator=validators.Number(gte=0),
        help=(
            "Estimated kilobytes of optional Lody checks to allow in any hour. "
            "Zero stops them. Observation and requests from the board continue."
        ),
    ),
]


@Parameter(name="*")
@dc.dataclass(frozen=True, slots=True)
class CommandDirectories:
    """Flattened XDG state, config, and cache flags of ``collect`` and ``serve``."""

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
