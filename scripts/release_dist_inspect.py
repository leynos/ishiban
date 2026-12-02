#!/usr/bin/env python3
"""Inspect built Ishiban distributions against the release packaging contract.

The release workflow builds exactly one pure wheel and one sdist, and every
consumer of those files relies on the same facts: the browser bundle is
present and self-consistent, the Alembic migrations travel with both
distributions, and no private state, credential, test or development file is
shipped. This command checks those facts directly on the archive bytes rather
than trusting the build configuration that produced them.

The member rules live in ``scripts/release_dist_archive.py``, the asset rules
in ``scripts/release_dist_assets.py``, and the whole-archive inspection in
``scripts/release_dist_rules.py``. Every module uses only the Python standard
library so the release jobs can run them under their pinned Python 3.14; see
``docs/release-process.md`` for why those scripts do not use Cyclopts.

``python3 -m scripts.release_dist_inspect dist`` reports every problem as a
GitHub annotation and exits non-zero when any rule fails.
"""

import argparse
import pathlib
import sys
import tarfile
import zipfile
import zlib

from scripts.release_dist_archive import DistributionError
from scripts.release_dist_rules import inspect

_DESCRIPTION = "Inspect built Ishiban distributions against the packaging contract."


def _parser() -> argparse.ArgumentParser:
    """Build the inspector's command line.

    Returns
    -------
    argparse.ArgumentParser
        The parser for one distribution-directory argument.
    """
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument("directory", type=pathlib.Path)
    return parser


def _escape_command(value: str) -> str:
    """Escape text for one GitHub workflow command.

    Returns
    -------
    str
        Text with ``%``, carriage return and newline encoded, so archive
        content cannot start a second workflow command.
    """
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv: list[str] | None = None) -> int:
    """Inspect the distributions, reporting failures as workflow annotations.

    Returns
    -------
    int
        Zero when every rule passes, otherwise one.
    """
    args = _parser().parse_args(argv)
    try:
        inspect(args.directory)
    except DistributionError as error:
        for problem in error.problems:
            print(
                f"::error title=release-dist-inspect::{_escape_command(problem)}",
                file=sys.stderr,
            )
        return 1
    except (
        EOFError,
        OSError,
        tarfile.TarError,
        UnicodeError,
        zipfile.BadZipFile,
        zlib.error,
    ) as error:
        print(
            "::error title=release-dist-inspect::cannot read distributions: "
            f"{_escape_command(str(error))}",
            file=sys.stderr,
        )
        return 1
    print(f"Distribution contract satisfied by {args.directory}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
