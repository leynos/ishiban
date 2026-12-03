"""Write exported feed files privately and replace them atomically.

A reader, such as an upload timer, must never see a half-written document, so
each file is written beside its destination and renamed into place.
"""

import contextlib
import os
import pathlib
import tempfile
import typing as typ

import msgspec

from ishiban.status_feed.page import render_feed_page

if typ.TYPE_CHECKING:
    from ishiban.status_feed.model import StatusFeed

FEED_JSON_NAME = "latest.json"
FEED_PAGE_NAME = "index.html"


def write_feed_files(
    feed: StatusFeed, directory: pathlib.Path, *, with_page: bool = False
) -> list[pathlib.Path]:
    """Write ``latest.json`` and, optionally, ``index.html`` from one feed.

    The page is replaced first, so a reader that sees a new ``latest.json``
    never finds an older page beside it. Without ``with_page``, a page left by
    an earlier export is removed rather than left to contradict the JSON.

    Returns
    -------
    list[pathlib.Path]
        The files now present for this export, JSON last.

    Examples
    --------
    >>> write_feed_files(feed, pathlib.Path("export"))  # doctest: +SKIP
    [PosixPath('export/latest.json')]
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    written: list[pathlib.Path] = []
    page = directory / FEED_PAGE_NAME
    if with_page:
        _replace_file(page, render_feed_page(feed).encode())
        written.append(page)
    else:
        page.unlink(missing_ok=True)
    document = directory / FEED_JSON_NAME
    _replace_file(document, msgspec.json.format(msgspec.json.encode(feed), indent=2))
    written.append(document)
    return written


def _replace_file(target: pathlib.Path, content: bytes) -> None:
    """Replace ``target`` with durable, owner-only content in one rename."""
    # mkstemp creates the file with mode 0600 in the destination directory, so
    # the rename stays on one filesystem and the content is never world-readable.
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    temporary = pathlib.Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
        raise
