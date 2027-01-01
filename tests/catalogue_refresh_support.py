"""Drive Studio catalogue refreshes under the real budget with controlled time.

``RefreshRig`` owns one clock for the admission file, the cache and the waits,
so a test decides when each permitted slot arrives. The fake ``lody`` is a real
executable, and its call log counts the commands that started.
"""

import asyncio
import contextlib
import dataclasses as dc
import datetime as dt
import json
import typing as typ

from ishiban.lody_admission import ACTIVE, Admission
from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.studio_catalogue_refresh import CatalogueRefresh
from ishiban.studio_lody import StudioLodyReader
from ishiban.studio_service import StudioService, StudioServiceConfig
from tests.lody_process_support import create_fake_lody

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

WORKSPACE_ID = "ws-1"
RESOURCES = ("machine", "agent-config", "agent-role", "project", "mcp")
_ANSWER = """\
import json
payload = json.loads(pathlib.Path({path!r}).read_text())[args[0]]
"""


def _envelope(*items: dict[str, object], workspace: str = WORKSPACE_ID) -> str:
    """Encode one successful catalogue response.

    Returns
    -------
    str
        JSON as the CLI would print it.
    """
    return json.dumps({"ok": True, "workspaceId": workspace, "items": items})


def machine(name: str, workspace: str = WORKSPACE_ID) -> str:
    """Answer a machine list with one named machine.

    Returns
    -------
    str
        JSON as the CLI would print it.
    """
    item = {
        "id": "m1",
        "name": name,
        "onlineStatus": "online",
        "canUse": True,
        "availability": {},
        "protocolCapabilities": {},
        "quota": [],
    }
    return _envelope(item, workspace=workspace)


@dc.dataclass(slots=True)
class RefreshRig:
    """Bind one service to a fake CLI, a real budget file and one clock."""

    directory: pathlib.Path
    now: float = 1_800_000_000.0
    waits: list[float] = dc.field(default_factory=list)
    _slots: asyncio.Semaphore = dc.field(default_factory=lambda: asyncio.Semaphore(0))
    _executable: str = ""
    _calls: pathlib.Path | None = None
    _answers: dict[str, str] = dc.field(default_factory=dict)

    def __post_init__(self) -> None:
        """Write the executable and its first answers."""
        source = _ANSWER.format(path=str(self.directory / "answers.json"))
        executable, self._calls = create_fake_lody(self.directory, source)
        self._executable = str(executable)
        self.answer(**dict.fromkeys(RESOURCES, _envelope()) | {"machine": machine("a")})

    def answer(self, **payloads: str) -> None:
        """Change what the CLI prints for some resources from now on."""
        self._answers |= payloads
        path = self.directory / "answers.json"
        path.write_text(json.dumps(self._answers), encoding="utf-8")

    @property
    def started(self) -> list[str]:
        """Resources whose command ran, in order."""
        if self._calls is None or not self._calls.exists():
            return []
        lines = self._calls.read_text(encoding="utf-8").splitlines()
        return [line.split("\t")[0] for line in lines]

    def service(self) -> StudioService:
        """Compose a service as a new process would, over the same files.

        Returns
        -------
        StudioService
            Service that the caller must close.
        """
        clock = CacheClock(lambda: dt.datetime.fromtimestamp(self.now, dt.UTC))
        reader = StudioLodyReader(
            executable=self._executable, refresh=CatalogueRefresh(sleep=self._wait)
        )
        return StudioService(
            StudioServiceConfig(
                workspace_id=WORKSPACE_ID,
                workspace_slug="leynos",
                cache_directory=self.directory / "cache",
                lody_reader=reader,
                clock=clock,
            )
        )

    @contextlib.contextmanager
    def budget(self) -> cabc.Iterator[Admission]:
        """Enable the production admission policy for the calling context.

        Yields
        ------
        Admission
            The interactive gate that ``ishiban serve`` would bind.
        """
        gate = Admission(
            self.directory / "budget",
            interactive=True,
            clock=lambda: self.now,
            jitter=lambda: 0,
        )
        with ACTIVE.set(gate):
            yield gate

    def grant(self, slots: int = 1) -> None:
        """Let that many waits end, each moving the clock by its own length."""
        for _ in range(slots):
            self._slots.release()

    async def _wait(self, seconds: float) -> None:
        """Stand in for sleeping until a slot opens."""
        self.waits.append(seconds)
        await self._slots.acquire()
        self.now += seconds


async def settled(
    read: cabc.Callable[[], cabc.Awaitable[dict[str, typ.Any]]],
) -> dict[str, typ.Any]:
    """Repeat a read as a client would until no refresh is unfinished.

    Returns
    -------
    dict
        The first payload with a null ``refresh``.
    """
    async with asyncio.timeout(30):
        while True:
            payload = await read()
            if payload["refresh"] is None:
                return payload
            await asyncio.sleep(0.01)
