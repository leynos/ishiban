"""Dispatch to the ``gh`` or ``curl`` stand-in and record every call.

Run as ``python release_fake_tools.py gh|curl ARGS...``. ``FAKE_CALLS`` names
the JSONL call log; the destination state directories are described in
``tests/release_fake_state.py``, ``tests/release_fake_github.py`` and
``tests/release_fake_pypi.py``.
"""

import json
import os
import pathlib
import sys

from tests.release_fake_github import gh
from tests.release_fake_pypi import curl


def _record(tool: str, args: list[str]) -> None:
    """Append one call to the shared call log."""
    with pathlib.Path(os.environ["FAKE_CALLS"]).open("a", encoding="utf-8") as calls:
        calls.write(json.dumps([tool, *args]) + "\n")


def main(argv: list[str]) -> int:
    """Dispatch to the stand-in named by the first argument.

    Returns
    -------
    int
        The stand-in's exit status.
    """
    tool, args = argv[0], argv[1:]
    _record(tool, args)
    return gh(args) if tool == "gh" else curl(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
