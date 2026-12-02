"""The packaged browser bundle resolves from the package, not the working tree."""

import contextlib
import shutil
import typing as typ

import pytest

from ishiban import web_resources

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib


def _package_root(monkeypatch: pytest.MonkeyPatch, root: pathlib.Path) -> None:
    """Point package-resource lookup at ``root`` for one test."""
    monkeypatch.setattr(
        web_resources.importlib.resources,
        "files",
        lambda _package: root,
    )


def _write_bundle(root: pathlib.Path) -> pathlib.Path:
    """Create a minimal installed bundle under ``root``.

    Returns
    -------
    pathlib.Path
        The created ``web`` directory holding ``index.html``.
    """
    web = root / "web"
    web.mkdir()
    (web / "index.html").write_text("<title>Ishiban</title>", encoding="utf-8")
    return web


def test_packaged_web_root_yields_the_installed_directory(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shipped entry document exposes the directory that holds its assets."""
    web = _write_bundle(tmp_path)
    (web / "app.js").write_text("export {};", encoding="utf-8")
    _package_root(monkeypatch, tmp_path)
    with web_resources.packaged_web_root() as directory:
        assert directory == web, "The context must yield the package's own directory."
        assert (directory / "app.js").is_file(), "Referenced assets must be present."


def test_missing_bundle_names_both_supported_remedies(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An incomplete distribution reports the wheel and source-build remedies."""
    _package_root(monkeypatch, tmp_path)
    with (
        pytest.raises(web_resources.WebResourceError) as error,
        web_resources.packaged_web_root(),
    ):
        pytest.fail("A missing bundle must not yield a directory.")
    message = str(error.value)
    assert "release wheel" in message, "The installed-distribution remedy must appear."
    assert "bun run build" in message, "The source-checkout remedy must appear."


class _Resource:
    """A minimal package resource whose loader has no filesystem path."""

    def __init__(self, path: pathlib.Path) -> None:
        """Wrap one source path for the fake loader."""
        self.path = path

    def joinpath(self, name: str) -> _Resource:
        """Return the child resource named ``name``.

        Returns
        -------
        _Resource
            The child resource.
        """
        return _Resource(self.path / name)

    def is_file(self) -> bool:
        """Return whether the wrapped path is a file.

        Returns
        -------
        bool
            Whether the path exists as a file.
        """
        return self.path.exists() and not self.path.is_dir()


def test_a_temporary_extraction_is_removed_after_the_context(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loader without a filesystem path stays extracted until exit."""
    web = _write_bundle(tmp_path)
    resource = _Resource(tmp_path)
    assert resource.joinpath("web").path == web, (
        "the fake loader must resolve the package web directory"
    )
    monkeypatch.setattr(
        web_resources.importlib.resources,
        "files",
        lambda _package: resource,
    )

    @contextlib.contextmanager
    def extract(_resource: _Resource) -> cabc.Iterator[pathlib.Path]:
        """Copy the fake resource to a temporary directory and clean it up.

        Yields
        ------
        pathlib.Path
            The extracted asset directory.
        """
        extracted = tmp_path / "extracted"
        shutil.copytree(web, extracted)
        try:
            yield extracted
        finally:
            shutil.rmtree(extracted)

    monkeypatch.setattr(web_resources.importlib.resources, "as_file", extract)
    with web_resources.packaged_web_root() as directory:
        extracted = directory
        assert (directory / "index.html").is_file(), (
            "the extracted entry document must be readable inside the context"
        )
    assert not extracted.exists(), "the extraction must end with the context"


def test_the_resource_lifetime_outlives_the_caller(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The yielded path stays usable until the surrounding context exits."""
    web = _write_bundle(tmp_path)
    _package_root(monkeypatch, tmp_path)
    seen: list[pathlib.Path] = []
    with web_resources.packaged_web_root() as directory:
        seen.append(directory)
        assert (seen[0] / "index.html").is_file(), (
            "The entry document must stay readable inside the context."
        )
    assert seen, "The context must have yielded one directory."
    assert web.is_dir(), "The installed directory must outlive the caller."
