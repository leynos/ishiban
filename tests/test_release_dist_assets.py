"""The release contract resolves every browser-asset reference.

The archive member rules are covered by ``tests/test_release_dist_inspect.py``;
this module isolates the HTML and CSS reference scan.
"""

import typing as typ

import pytest

from scripts import release_dist_inspect as inspector
from tests import release_dist_support as support

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.parametrize(
    ("files", "fragment"),
    [
        (
            {"styles.css": b"@font-face { src: url(fonts/board.woff2); }"},
            "board.woff2",
        ),
        ({"index.html": b'<script src="missing.js"></script>'}, "missing.js"),
        ({"styles.css": b'@import "fonts.css";'}, "fonts.css"),
        ({"styles.css": b'body { background: URL("missing.js"); }'}, "missing.js"),
        (
            {
                "styles.css": (
                    b"/* url(commented.svg) */ body { background: url(missing.png); }"
                )
            },
            "missing.png",
        ),
        (
            {"index.html": b'<script src="/missing//../app.js"></script>'},
            "missing/app.js",
        ),
        (
            {"styles.css": ".İ { background: URL(xapp.js); }".encode()},
            "xapp.js",
        ),
    ],
    ids=[
        "css-font",
        "html-script",
        "css-import",
        "uppercase-url",
        "after-comment",
        "empty-segment",
        "unicode-casefold",
    ],
)
def test_a_local_reference_must_be_packaged(
    tmp_path: pathlib.Path, files: dict[str, bytes], fragment: str
) -> None:
    """Local CSS urls and relative HTML references must resolve in the bundle."""
    support.reject_web(tmp_path, files, fragment)


def test_root_relative_css_urls_resolve_without_a_double_slash(
    tmp_path: pathlib.Path,
) -> None:
    """A CSS ``url("/app.js")`` names the packaged asset, not ``web//app.js``."""
    support.write_web_pair(
        tmp_path, {"styles.css": b'body { background: url("/app.js"); }'}
    )
    inspector.inspect(tmp_path)


@pytest.mark.parametrize(
    "files",
    [
        {
            "index.html": (
                b'<link href="styles.css"><script src="app.js?v=1#entry"></script>'
            )
        },
        {
            "styles.css": (
                b"""body { background: url("data:image/svg+xml,%3Cfilter id='a'%3E"""
                b"""url(%23a)%3C/filter%3E"); }"""
            )
        },
        {"index.html": b'<script src="/./app.js"></script>'},
        {"index.html": b'<script src="/app.js"></script>'},
        {"index.html": b'<script src="/../app.js"></script>'},
        {"index.html": b'<script src="HTTPS://example.test/app.js"></script>'},
        {"styles.css": b"body { background: url(HTTPS://example.test/a.woff2); }"},
        {
            "styles.css": (
                b"/* url(commented.svg) */ .badge::after "
                b'{ content: "url(displayed.svg)"; }'
            )
        },
    ],
    ids=[
        "relative-and-query",
        "nested-data-uri",
        "dot-segment",
        "root-relative",
        "root-parent",
        "uppercase-html-remote",
        "uppercase-remote",
        "comment-and-content",
    ],
)
def test_a_valid_web_reference_set_is_accepted(
    tmp_path: pathlib.Path, files: dict[str, bytes]
) -> None:
    """Relative, query-bearing and nested data-URI references are all valid."""
    support.accept_web(tmp_path, files)
