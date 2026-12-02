"""Install built distributions into clean environments and serve the board.

The suite is deselected by default and runs from ``make test-dist`` after the
frontend has been built. It proves the published contract: a wheel installed
into a fresh supported Python environment (3.14+), with no checkout, Bun or
Node on its ``PATH``, initializes its packaged migrations, collects from a
fake Lody and serves the exact browser assets the archive carries. The wheel
built from the sdist is exercised the same way, so the source-build path is
covered too.
"""

import shutil
import sys
import typing as typ

import pytest

if typ.TYPE_CHECKING:
    import pathlib

from installed_artefact_support import (
    INSTALL_TIMEOUT,
    REPO_ROOT,
    Distribution,
    build_environment,
    build_from_sdist,
    collect,
    create_venv,
    dist_directory,
    inspect_distributions,
    install,
    run,
    sanitized_environment,
    uv,
    wheel_web,
)
from installed_server_support import ServeRequest, serve

pytestmark = [
    pytest.mark.distribution,
    # The helpers allow 300 seconds each for the wheel build and install.
    pytest.mark.timeout(900),
    pytest.mark.skipif(
        sys.platform == "win32",
        reason="The installed-artefact suite drives POSIX process groups.",
    ),
]


def test_prebuilt_artefacts_can_come_from_an_explicit_directory(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI may hand the suite a directory it has already built."""
    monkeypatch.setenv("ISHIBAN_DIST_DIR", str(tmp_path))
    assert dist_directory() == tmp_path, "The override must select that directory."


def test_a_relative_distribution_directory_is_resolved(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative override must survive child commands in other directories."""
    directory = tmp_path / "dist"
    directory.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ISHIBAN_DIST_DIR", "dist")

    assert dist_directory() == directory.resolve(), (
        "the configured directory must be absolute before use"
    )


@pytest.fixture(scope="module")
def distributions(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Distribution]:
    """Return the direct wheel and the wheel built from the sdist.

    Returns
    -------
    dict[str, Distribution]
        The two distributions keyed by ``direct`` and ``sdist``.
    """
    directory = dist_directory()
    inspect_distributions(directory)
    wheel = next(directory.glob("ishiban-*.whl"))
    sdist = next(directory.glob("ishiban-*.tar.gz"))
    scratch = tmp_path_factory.mktemp("sdist-wheel")
    environment = build_environment(scratch)
    assert shutil.which("bun", path=environment["PATH"]) is None, (
        "the sdist rebuild must not find Bun"
    )
    assert shutil.which("node", path=environment["PATH"]) is None, (
        "the sdist rebuild must not find Node"
    )
    sdist_wheel = build_from_sdist(scratch, sdist, env=environment)
    return {
        "direct": Distribution(wheel, wheel_web(wheel)),
        "sdist": Distribution(sdist_wheel, wheel_web(sdist_wheel)),
    }


@pytest.fixture(scope="module")
def constraints(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """Export the locked runtime constraints for the clean installations.

    Returns
    -------
    pathlib.Path
        Requirements file holding the locked runtime pins.
    """
    path = tmp_path_factory.mktemp("constraints") / "constraints.txt"
    run(
        [
            uv(),
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements.txt",
            "--no-hashes",
            "--output-file",
            str(path),
        ],
        cwd=REPO_ROOT,
        timeout=INSTALL_TIMEOUT,
    )
    return path


@pytest.mark.parametrize("variant", ["direct", "sdist"])
def test_the_installed_distribution_serves_without_bun(
    variant: str,
    distributions: dict[str, Distribution],
    constraints: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """A clean environment serves the packaged board with no checkout or Bun."""
    distribution = distributions[variant]
    venv = create_venv(tmp_path)
    install(venv, distribution.wheel, constraints)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    environment = sanitized_environment(tmp_path, fake_bin)
    assert shutil.which("bun", path=environment["PATH"]) is None, (
        "The installed application must not require Bun."
    )
    assert shutil.which("node", path=environment["PATH"]) is None, (
        "The installed application must not require Node."
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    installed = run(
        [str(venv / "bin" / "python"), "-c", "import ishiban; print(ishiban.__file__)"],
        cwd=elsewhere,
        env=environment,
    )
    assert str(venv) in installed.stdout, "The imports must come from the installation."
    help_text = run(
        [str(venv / "bin" / "ishiban"), "--help"], cwd=elsewhere, env=environment
    )
    assert "serve" in help_text.stdout, "The installed CLI must expose its commands."
    state = collect(venv, tmp_path, fake_bin)
    serve(
        ServeRequest(
            distribution=distribution,
            venv=venv,
            state=state,
            directory=tmp_path,
            fake_bin=fake_bin,
            calls=fake_bin / "calls.log",
        )
    )
