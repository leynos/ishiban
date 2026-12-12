"""Build, install, collect from and serve real Ishiban distributions.

The helpers here are shared by ``tests/test_installed_artefact.py``; they use
only the running interpreter, uv and the built archives, so the suite can
prove the published wheel needs no checkout, Bun or Node. Every subprocess is
bounded, and each server or collector runs in its own process group so a
failed assertion cannot leak a child.
"""

import contextlib
import dataclasses as dc
import os
import pathlib
import shutil
import signal
import sqlite3
import subprocess  # ruff: ignore[suspicious-subprocess-import] - exercises real distributions.
import sys
import typing as typ
import zipfile

import pytest
from distribution_support import wait_for_journal
from lody_process_support import create_fake_lody

from scripts import release_dist_inspect

if typ.TYPE_CHECKING:
    import collections.abc as cabc

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB_ASSETS = ("index.html", "app.js", "styles.css", "favicon.ico", "favicon.png")
EXPECTED_HEAD = "0002_repository_default_branches"
BUILD_TIMEOUT = 300
INSTALL_TIMEOUT = 300
START_TIMEOUT = 30
STOP_TIMEOUT = 10


def require(*, condition: bool, message: str) -> None:
    """Raise an assertion failure when a distribution contract does not hold.

    Raises
    ------
    AssertionError
        If ``condition`` is false.
    """
    if not condition:
        raise AssertionError(message)


@contextlib.contextmanager
def process_group[ProcessT: subprocess.Popen[typ.Any]](
    process: ProcessT,
) -> cabc.Iterator[ProcessT]:
    """Own a child process group and force-clean it on every exit path.

    Yields
    ------
    ProcessT
        The child whose process group this context owns.
    """
    try:
        yield process
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


@dc.dataclass(frozen=True, slots=True)
class Distribution:
    """One wheel under test and the browser assets it must serve."""

    wheel: pathlib.Path
    web: dict[str, bytes]


def run(
    command: cabc.Sequence[str],
    *,
    cwd: pathlib.Path,
    timeout: int = INSTALL_TIMEOUT,
    env: cabc.Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one bounded command without a shell, failing on a non-zero status.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The completed process with captured text output.

    Raises
    ------
    AssertionError
        If the command exits non-zero.
    """
    completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv, no shell.
        list(command),
        cwd=cwd,
        env=None if env is None else dict(env),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if completed.returncode != 0:
        message = (
            f"{' '.join(command)} failed ({completed.returncode}):\n"
            f"{completed.stdout[-2000:]}\n{completed.stderr[-2000:]}"
        )
        raise AssertionError(message)
    return completed


def uv() -> str:
    """Return the uv executable the distribution tests build with.

    Returns
    -------
    str
        Absolute path to the uv executable.

    Raises
    ------
    AssertionError
        If uv is not on the test environment's path.
    """
    found = shutil.which("uv")
    if found is None:
        message = "The installed-artefact suite requires uv."
        raise AssertionError(message)
    return found


def wheel_web(wheel: pathlib.Path) -> dict[str, bytes]:
    """Read the browser assets a wheel carries.

    Returns
    -------
    dict[str, bytes]
        Asset name to its exact packaged bytes.
    """
    with zipfile.ZipFile(wheel) as archive:
        return {name: archive.read(f"ishiban/web/{name}") for name in WEB_ASSETS}


def dist_directory() -> pathlib.Path:
    """Return the prebuilt distribution directory, failing with the remedy.

    Returns
    -------
    pathlib.Path
        Directory holding one wheel and one sdist.
    """
    configured = os.environ.get("ISHIBAN_DIST_DIR")
    directory = pathlib.Path(configured).resolve() if configured else REPO_ROOT / "dist"
    require(
        condition=directory.is_dir(),
        message=(
            f"No distributions in {directory}; run 'make build-release' first or "
            "set ISHIBAN_DIST_DIR to a directory containing one wheel and one sdist."
        ),
    )
    return directory


def inspect_distributions(directory: pathlib.Path) -> None:
    """Require the distributions to satisfy the archive contract."""
    try:
        release_dist_inspect.inspect(directory)
    except release_dist_inspect.DistributionError as error:
        pytest.fail("Invalid release distributions:\n" + "\n".join(error.problems))


def build_environment(directory: pathlib.Path) -> dict[str, str]:
    """Return a rebuild environment without Bun, Node or a project venv.

    The host often keeps ``uv`` beside unrelated tools such as ``node``, so
    the PATH names a private directory holding only a ``uv`` link. That makes
    the sdist rebuild prove it needs no frontend toolchain rather than merely
    finding none in one particular installation layout.

    Returns
    -------
    dict[str, str]
        A PATH containing only the selected uv executable.
    """
    home = directory / "build-home"
    temporary = directory / "build-tmp"
    binaries = directory / "build-bin"
    home.mkdir(exist_ok=True)
    temporary.mkdir(exist_ok=True)
    binaries.mkdir(exist_ok=True)
    link = binaries / "uv"
    if not link.exists():
        link.symlink_to(uv())
    return {
        "PATH": str(binaries),
        "HOME": str(home),
        "TMPDIR": str(temporary),
    }


def build_from_sdist(
    directory: pathlib.Path,
    sdist: pathlib.Path,
    *,
    env: cabc.Mapping[str, str] | None = None,
) -> pathlib.Path:
    """Build the wheel from the sdist exactly as the release workflow does.

    Returns
    -------
    pathlib.Path
        The single wheel produced from the sdist archive.
    """
    output = directory / "sdist-wheel"
    run(
        [uv(), "build", "--wheel", "--out-dir", str(output), str(sdist)],
        cwd=directory,
        timeout=BUILD_TIMEOUT,
        env=env,
    )
    wheels = sorted(output.glob("ishiban-*.whl"))
    require(
        condition=len(wheels) == 1,
        message=f"The sdist must build exactly one wheel, got {wheels}",
    )
    shutil.copyfile(sdist, output / sdist.name)
    inspect_distributions(output)
    return wheels[0]


def create_venv(directory: pathlib.Path) -> pathlib.Path:
    """Create a clean supported-Python environment without pip.

    Returns
    -------
    pathlib.Path
        The created virtual environment.
    """
    venv = directory / "venv"
    run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)],
        cwd=directory,
        timeout=INSTALL_TIMEOUT,
    )
    return venv


def install(venv: pathlib.Path, wheel: pathlib.Path, constraints: pathlib.Path) -> None:
    """Install one wheel with the lock-derived runtime constraints."""
    run(
        [
            uv(),
            "pip",
            "install",
            "--python",
            str(venv / "bin" / "python"),
            "--constraint",
            str(constraints),
            str(wheel),
        ],
        cwd=wheel.parent,
        timeout=INSTALL_TIMEOUT,
    )


def sanitized_environment(
    directory: pathlib.Path, fake_bin: pathlib.Path
) -> dict[str, str]:
    """Return a PATH with only the clean environment and the fake Lody.

    Returns
    -------
    dict[str, str]
        The sanitized child environment.
    """
    home = directory / "home"
    temporary = directory / "tmp"
    home.mkdir(exist_ok=True)
    temporary.mkdir(exist_ok=True)
    return {
        "PATH": os.pathsep.join((str(directory / "venv" / "bin"), str(fake_bin))),
        "HOME": str(home),
        "TMPDIR": str(temporary),
        "PYTHONUNBUFFERED": "1",
    }


def fake_lody(fake_bin: pathlib.Path) -> pathlib.Path:
    """Install the shared fake Lody fixture under the sanitized PATH.

    Returns
    -------
    pathlib.Path
        The fake Lody command log.
    """
    catalogue = (REPO_ROOT / "tests" / "fixtures" / "lody-catalogue.json").read_text(
        encoding="utf-8"
    )
    events = (REPO_ROOT / "tests" / "fixtures" / "lody-observer.jsonl").read_text(
        encoding="utf-8"
    )
    events += (
        REPO_ROOT / "tests" / "fixtures" / "lody-observer-activity.jsonl"
    ).read_text(encoding="utf-8")
    fake, calls = create_fake_lody(
        fake_bin,
        f"payload = {catalogue!r} if 'list' in args else {events!r}",
        linger_after_output=120,
    )
    fake.rename(fake_bin / "lody")
    return calls


def collect(
    venv: pathlib.Path,
    directory: pathlib.Path,
    fake_bin: pathlib.Path,
) -> pathlib.Path:
    """Run the installed collector and return its migrated state directory.

    Returns
    -------
    pathlib.Path
        The state directory holding the migrated database.

    Raises
    ------
    AssertionError
        If the collector fails to start, migrate or stop cleanly.
    """
    state = directory / "state"
    calls = fake_lody(fake_bin)
    environment = sanitized_environment(directory, fake_bin)
    database = state / "observatory.sqlite3"
    with (
        subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv, no shell.
            [
                str(venv / "bin" / "ishiban"),
                "collect",
                "--workspace",
                "leynos",
                "--state-directory",
                str(state),
                "--no-github",
            ],
            cwd=directory / "elsewhere",
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as process,
        process_group(process),
    ):
        try:
            wait_for_journal(
                database,
                process,
                "SELECT count(*) FROM source_events WHERE source = 'lody.observe'",
                timeout=START_TIMEOUT,
            )
        except AssertionError as error:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            _, stderr = process.communicate(timeout=STOP_TIMEOUT)
            message = f"{error}\nCollector stderr:\n{stderr[-2000:]}"
            raise AssertionError(message) from error
        os.killpg(process.pid, signal.SIGINT)
        _, stderr = process.communicate(timeout=STOP_TIMEOUT)
        require(
            condition=process.returncode in {0, 130},
            message=f"The installed collector must stop cleanly: {stderr[-2000:]}",
        )
    with contextlib.closing(sqlite3.connect(database)) as connection:
        head = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    require(
        condition=head == (EXPECTED_HEAD,),
        message="The installed collector must migrate first.",
    )
    require(
        condition=calls.is_file(),
        message="The fake Lody must record the collector's commands.",
    )
    return state
