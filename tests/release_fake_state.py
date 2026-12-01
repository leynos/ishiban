"""Shared state-directory helpers for the release fake tools.

The stand-ins for ``gh`` and ``curl`` hold release state in directories named
by environment variables, so tests can control the GitHub Release and PyPI
holdings without network access.
"""

import os
import pathlib

#: Where the fake PyPI index says each file can be downloaded from.
FILES_URL = "https://files.example.test/packages/"


def directory(variable: str) -> pathlib.Path:
    """Return the state directory named by ``variable``, creating it.

    Returns
    -------
    pathlib.Path
        The existing or newly created state directory.
    """
    found = pathlib.Path(os.environ[variable])
    found.mkdir(parents=True, exist_ok=True)
    return found
