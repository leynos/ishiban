"""Resolve the browser bundle installed alongside the Python package.

The bundle is a package resource, so ``serve`` must never resolve it from the
process working directory. ``importlib.resources`` keeps the wheel's ownership
of the files: it serves them directly from the installed package where the
loader exposes a real directory, and falls back to a temporary extraction for
loaders such as zip imports. The caller owns that temporary directory by
holding the context open for as long as it serves the files.
"""

import contextlib
import importlib.resources
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

#: The two supported ways to supply a missing bundle, shared by every error.
REMEDIES = (
    "Install an ishiban release wheel that ships the browser bundle, or run "
    "'bun run build' in a source checkout before serving."
)


class WebResourceError(Exception):
    """The packaged browser bundle is missing or has no entry document.

    Parameters
    ----------
    message : str
        Safe diagnostic naming the missing resource and both remedies.
    """


@contextlib.contextmanager
def packaged_web_root() -> cabc.Iterator[pathlib.Path]:
    """Yield the installed browser bundle's directory for the server lifetime.

    The context must stay open while the files are served, because a package
    loader without a real directory extracts the bundle to a temporary path
    that is removed when the context exits.

    Yields
    ------
    pathlib.Path
        Directory holding ``index.html`` and the assets it references.

    Raises
    ------
    WebResourceError
        If the installed package does not ship an ``index.html`` entry point.

    Examples
    --------
    >>> with packaged_web_root() as root:  # doctest: +SKIP
    ...     assert (root / "index.html").is_file()
    """
    web = importlib.resources.files("ishiban").joinpath("web")
    if not web.joinpath("index.html").is_file():
        message = (
            f"The packaged browser bundle has no index.html at {web!r}. {REMEDIES}"
        )
        raise WebResourceError(message)
    with importlib.resources.as_file(web) as directory:
        yield directory


@contextlib.contextmanager
def selected_web_root(web_root: pathlib.Path | None) -> cabc.Iterator[pathlib.Path]:
    """Yield an explicit development directory, or else the installed bundle.

    For example, ``selected_web_root(None)`` serves the packaged browser bundle.

    Yields
    ------
    pathlib.Path
        Absolute asset directory holding ``index.html``.

    Raises
    ------
    WebResourceError
        If the chosen directory has no entry document.
    """
    if web_root is None:
        with packaged_web_root() as assets:
            yield assets
        return
    assets = web_root.resolve()
    if not (assets / "index.html").is_file():
        message = f"The web root {assets} does not contain index.html."
        raise WebResourceError(message)
    yield assets
