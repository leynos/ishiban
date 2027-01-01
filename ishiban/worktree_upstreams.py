"""Read the upstream branch that a Lody worktree on this machine tracks.

Lody reports a session's local branch but not its upstream. Git's own tracking
configuration is the evidence, so only sessions whose worktree is on the
collector's machine have any. A session that ran elsewhere has no answer here,
which is not the same as having no upstream.
"""

import asyncio
import dataclasses as dc
import pathlib
import re
import typing as typ

from ishiban.commands import GIT, ByteRead, Command, run_bytes
from ishiban.pr_inference import Inference, Upstream
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_FIELDS = "%(HEAD)%09%(upstream:remotename)%09%(upstream:remoteref)"
_HEADS = "refs/heads/"
_READ = ByteRead(65_536, 5.0, b"", "Git output exceeds its bound.")
_GITHUB_REMOTE = re.compile(
    r"(?:https://(?:[^/@]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?"
)


class UnreadableWorktreeError(Exception):
    """Git gave no usable answer, so the upstream remains unknown."""


def lody_data_directory(
    environ: cabc.Mapping[str, str], home: pathlib.Path
) -> pathlib.Path:
    """Locate Lody's data as Lody does.

    Returns
    -------
    pathlib.Path
        ``LODY_DATA_DIR`` when set, or else ``~/.lody``.
    """
    override = environ.get("LODY_DATA_DIR", "").strip()
    return pathlib.Path(override).resolve() if override else home / ".lody"


@dc.dataclass(frozen=True, slots=True)
class WorktreeUpstreams:
    """Find worktrees below one Lody data directory and ask Git about them."""

    root: pathlib.Path
    executable: str = "git"

    async def worktrees(self) -> dict[str, pathlib.Path]:
        """List the worktrees on this machine by session.

        Returns
        -------
        dict
            Empty when Lody has none here or its directory cannot be read.
        """
        return await asyncio.to_thread(self._scan)

    def _scan(self) -> dict[str, pathlib.Path]:
        """Find ``repos/<repository>/worktrees/<session>``, without its contents.

        Returns
        -------
        dict
            One directory for each session.
        """
        try:
            found = list((self.root / "repos").glob("*/worktrees/*/.git"))
        except OSError:
            return {}
        return {marker.parent.name: marker.parent for marker in found}

    async def read(self, worktree: pathlib.Path) -> Inference | None:
        """Ask Git what the checked-out branch tracks.

        Returns
        -------
        Inference or None
            An unconfirmed upstream, a confirmed absence, or None when Git could
            not answer.
        """
        try:
            tracking = await self._tracking(worktree)
            if tracking is None:
                return Inference(None)
            remote, branch = tracking
            url = await self._git(worktree, "remote", "get-url", "--", remote)
        except UnreadableWorktreeError:
            return None
        match = _GITHUB_REMOTE.fullmatch(url.strip())
        # GitHub cannot have a pull request from a branch on another host.
        if match is None:
            return Inference(None)
        return Inference(Upstream(match[1].lower(), branch), is_confirmed=False)

    async def _tracking(self, worktree: pathlib.Path) -> tuple[str, str] | None:
        """Read the remote and branch that HEAD's branch is configured to track.

        A deleted remote branch still counts, because its merged pull request is
        the one to find.

        Returns
        -------
        tuple or None
            None for a detached HEAD or a branch without a remote upstream.
        """
        # Only branches at HEAD's commit can be checked out here, which keeps the
        # answer small in a repository with many branches.
        listing = await self._git(
            worktree, "for-each-ref", "--points-at=HEAD", f"--format={_FIELDS}", _HEADS
        )
        for line in listing.splitlines():
            head, _, tracked = line.partition("\t")
            remote, _, ref = tracked.partition("\t")
            if head != "*":
                continue
            is_remote = remote not in {"", "."}
            if is_remote and ref.startswith(_HEADS):
                return remote, ref.removeprefix(_HEADS)
        return None

    async def _git(self, worktree: pathlib.Path, *args: str) -> str:
        """Run one read-only Git query in a worktree.

        Returns
        -------
        str
            Its complete output.

        Raises
        ------
        UnreadableWorktreeError
            If Git is missing, fails, stalls or prints too much.
        """
        command = Command(GIT, self.executable, ("-C", str(worktree), *args))
        try:
            output, code = await run_bytes(command, read=_READ)
        except (OSError, ProtocolError) as error:
            raise UnreadableWorktreeError from error
        if code != 0:
            raise UnreadableWorktreeError
        return output.decode(errors="replace")
