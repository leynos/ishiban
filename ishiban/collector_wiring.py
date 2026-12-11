"""Configuration and state-directory ownership for the collector.

For example, ``CollectorOptions(github=False)`` omits GitHub enrichment, and
``collector_lock`` excludes a second collector from one state directory.
"""

import contextlib
import dataclasses as dc
import fcntl
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.github_pr import GitHubTransport


@dc.dataclass(frozen=True, slots=True)
class CollectorOptions:
    """Configure one collector's optional collaborators and cache ownership.

    For example, ``CollectorOptions(github=False)`` omits GitHub enrichment,
    while an injected ``default_branches`` cache is shared with the caller.

    Examples
    --------
    >>> CollectorOptions(github=False).github
    False
    """

    executable: str = "lody"
    github: bool = True
    default_branches: DefaultBranchCache | None = None
    github_transport: GitHubTransport | None = None
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] | None = None


def observe_command(executable: str, workspace: str) -> tuple[str, ...]:
    """Build the bounded read-only Lody observer command tuple.

    Returns
    -------
    tuple[str, ...]
        CLI argv launching ``lody session observe --follow`` for ``workspace``.
    """
    return (
        executable,
        "session",
        "observe",
        "--workspace",
        workspace,
        "--all",
        "--jsonl",
        "--follow",
    )


@contextlib.contextmanager
def collector_lock(directory: pathlib.Path) -> cabc.Iterator[None]:
    """Exclude a second collector; for example, lock the shared state directory.

    Yields
    ------
    None
        Exclusive ownership of the collector state directory.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "collector.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
