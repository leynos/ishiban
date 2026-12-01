"""The packaged browser bundle resolves from the package, not the working tree."""

import typing as typ

import pytest

from ishiban import web_resources

if typ.TYPE_CHECKING:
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
