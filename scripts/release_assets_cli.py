#!/usr/bin/env python3
"""Command-line entry point for the release-asset reconciliation commands.

``release.yml`` runs this module from the workspace root as
``python3 -m scripts.release_assets_cli``, with the workflow's pinned Python
3.14 and the standard library alone: it executes inside the job that holds
the PyPI publishing token, so it resolves no third-party code (Cyclopts or
Cuprum) at release time, and every network call stays in the workflow's
``curl`` and ``gh`` steps. That is the documented exception to the scripting
standards' Cyclopts, Cuprum, and Python 3.14 defaults. Each subcommand is one
step of ``release.yml``: ``carryover`` (``draft-release``), ``stage-pypi``
(``publish-pypi``), then ``stage-github``, ``check-fetched``,
``check-provenance``, and ``verify`` (``github-assets`` and ``finalize``).
The reconciliation logic itself lives in ``scripts/release_assets.py`` and
``scripts/release_github_upload.py``; this module only wires it to ``argparse``
and the workflow's ``GITHUB_OUTPUT`` protocol.
"""

import argparse
import os
import pathlib
import sys
import typing as typ

from scripts.release_assets import (
    ReleaseAssetError,
    incomplete_assets,
    unindexed,
)
from scripts.release_github_upload import (
    check_fetched,
    check_provenance,
    stage_github,
)
from scripts.release_staging import (
    State,
    apply_pypi_actions,
    carryover,
    plan_pypi,
    verify,
)

_DESCRIPTION = "Reconcile release assets across PyPI and the GitHub Release."


def _parser() -> argparse.ArgumentParser:
    """Build the command-line interface the release workflow calls.

    Returns
    -------
    argparse.ArgumentParser
        The parser for the reconciliation commands.
    """
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument("command", choices=_COMMANDS)
    parser.add_argument("--publish", type=pathlib.Path, required=True)
    parser.add_argument("--assets", type=pathlib.Path)
    parser.add_argument("--index", type=pathlib.Path)
    parser.add_argument("--github-files", type=pathlib.Path)
    parser.add_argument("--provenance", type=pathlib.Path)
    parser.add_argument("--bundles", type=pathlib.Path)
    parser.add_argument("--output", type=pathlib.Path)
    return parser


def _path(args: argparse.Namespace, option: str) -> pathlib.Path:
    """Return a path option the chosen command requires.

    Returns
    -------
    pathlib.Path
        The supplied path.

    Raises
    ------
    ReleaseAssetError
        When the command was invoked without the required option.
    """
    value = getattr(args, option)
    if value is None:
        msg = f"--{option.replace('_', '-')} is required for {args.command}"
        raise ReleaseAssetError(msg)
    return value


def _write_output(destination: pathlib.Path, name: str, *, value: bool) -> None:
    """Append one ``true``/``false`` step output for the workflow.

    ``main`` supplies the destination so this helper never reads ambient
    state; the path comes from the workflow's ``GITHUB_OUTPUT`` file.
    """
    with destination.open("a", encoding="utf-8") as output:
        output.write(f"{name}={str(value).lower()}\n")


def _carryover(state: State) -> None:
    """Print the names to download from the GitHub Release, one per line."""
    for name in carryover(state):
        print(name)


def _stage_pypi(
    state: State, args: argparse.Namespace, destination: pathlib.Path | None
) -> None:
    """Stage PyPI's upload set and report whether anything remains."""
    # Without the index PyPI looks empty, so every artefact would be treated as
    # unpublishable rather than skipped.
    _path(args, "index")
    planned = plan_pypi(
        state,
        _path(args, "github_files"),
        _path(args, "provenance"),
    )
    for notice in planned.notices():
        print(notice)
    apply_pypi_actions(planned)
    if not planned.remaining:
        print("Every artefact is already on PyPI; nothing to publish.")
    _write_output(_required_output(destination), "remaining", value=planned.remaining)


def _stage_github(
    state: State, args: argparse.Namespace, destination: pathlib.Path | None
) -> None:
    """Stage GitHub's upload set and print PyPI's files as TSV rows."""
    # Without the index PyPI looks empty, so every artefact would be staged
    # from the local build instead of fetched from PyPI's published bytes.
    _path(args, "index")
    output = _path(args, "output")
    fetch = stage_github(state, _path(args, "bundles"), output)
    for name, url in fetch:
        print(f"{name}\t{url}")
    pending = bool(fetch) or any(output.iterdir())
    _write_output(_required_output(destination), "pending", value=pending)


def _check_fetched(state: State, args: argparse.Namespace) -> None:
    """Check every fetched PyPI file against PyPI's digest."""
    # Without the index there is no digest to compare against, so the check
    # would pass over every fetched file without examining one.
    _path(args, "index")
    check_fetched(state, _path(args, "output"))


def _check_provenance(state: State, args: argparse.Namespace) -> None:
    """Check every fetched PyPI file against approved build provenance."""
    # Without the index the plan holds no PyPI names, so there would be
    # nothing to check; refuse rather than silently verifying nothing.
    _path(args, "index")
    check_provenance(
        state,
        _path(args, "output"),
        _path(args, "provenance"),
    )


def _require_indexed(args: argparse.Namespace) -> None:
    """Fail unless every local artefact appears in the PyPI index.

    Raises
    ------
    ReleaseAssetError
        When the index is stale or incomplete.
    """
    missing = unindexed(_path(args, "publish"), _path(args, "index"))
    if missing:
        msg = f"PyPI index is missing: {', '.join(missing)}"
        raise ReleaseAssetError(msg)
    print("Every local artefact appears in the PyPI index.")


def _drop_incomplete(args: argparse.Namespace) -> None:
    """Print ``id<TAB>name`` for each untrustworthy expected GitHub asset."""
    for asset_id, name in incomplete_assets(
        _path(args, "publish"), _path(args, "assets"), args.bundles
    ):
        print(f"{asset_id}\t{name}")


def _verify(state: State, args: argparse.Namespace) -> None:
    """Fail on any artefact or bundle the two destinations disagree on.

    Raises
    ------
    ReleaseAssetError
        When the destinations disagree or the bundles are unattached.
    """
    problems = verify(state, _path(args, "bundles"))
    if problems:
        raise ReleaseAssetError("; ".join(problems))
    print("PyPI and the GitHub Release hold the same bytes for every artefact.")


_COMMANDS = (
    "carryover",
    "stage-pypi",
    "stage-github",
    "check-fetched",
    "check-provenance",
    "require-indexed",
    "drop-incomplete",
    "verify",
)


def _unsupported(command: str) -> typ.NoReturn:
    """Raise for a command argparse admitted but the dispatch does not know.

    Raises
    ------
    ReleaseAssetError
        Always; the command is outside the closed dispatch.
    """
    msg = f"unsupported command: {command}"
    raise ReleaseAssetError(msg)


def _required_output(destination: pathlib.Path | None) -> pathlib.Path:
    """Return the step output path, refusing a stage command without one.

    Returns
    -------
    pathlib.Path
        The workflow's ``GITHUB_OUTPUT`` file.

    Raises
    ------
    ReleaseAssetError
        When a staging command runs without a step output file.
    """
    if destination is None:
        msg = "GITHUB_OUTPUT is required for stage commands"
        raise ReleaseAssetError(msg)
    return destination


def _dispatch(
    state: State, args: argparse.Namespace, destination: pathlib.Path | None
) -> None:
    """Run the selected stateful reconciliation command."""
    match args.command:
        case "carryover":
            _carryover(state)
        case "stage-pypi":
            _stage_pypi(state, args, destination)
        case "stage-github":
            _stage_github(state, args, destination)
        case "check-fetched":
            _check_fetched(state, args)
        case "check-provenance":
            _check_provenance(state, args)
        case "verify":
            _verify(state, args)
        case _:
            _unsupported(args.command)


def _run_without_state(args: argparse.Namespace) -> bool:
    """Run a command that needs no staged-state object.

    Returns
    -------
    bool
        Whether the command was handled here.
    """
    match args.command:
        case "require-indexed":
            _require_indexed(args)
            return True
        case "drop-incomplete":
            _drop_incomplete(args)
            return True
        case _:
            return False


def main(argv: list[str] | None = None) -> int:
    """Run one reconciliation command; report failures as annotations.

    Returns
    -------
    int
        Zero on success, otherwise one.
    """
    args = _parser().parse_args(argv)
    try:
        if _run_without_state(args):
            return 0
        state = State.load(args.publish, args.index, _path(args, "assets"))
        destination = (
            pathlib.Path(os.environ["GITHUB_OUTPUT"])
            if args.command in {"stage-pypi", "stage-github"}
            and "GITHUB_OUTPUT" in os.environ
            else None
        )
        _dispatch(state, args, destination)

    except (ReleaseAssetError, OSError, KeyError, ValueError) as error:
        print(f"::error title=release-assets::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
