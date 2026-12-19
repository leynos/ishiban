"""Check that the packaged browser bundle references only shipped assets.

The browser bundle is five files: ``index.html``, ``app.js``, ``styles.css``
and two favicons. The entry document names its stylesheet and script with
root-relative URLs, and Tailwind may emit local ``url()`` references for
fonts or images. A reference whose target is missing would make the installed
application render incorrectly, so the release contract checks every one
against the member list of the archive that carries the bundle.

It uses only the Python standard library so the release jobs can run it under
their pinned Python 3.14 without resolving third-party packages.
"""

import html.parser
import re
import typing as typ

if typ.TYPE_CHECKING:
    from scripts.release_dist_archive import Archive

WEB_DIRECTORY = "ishiban/web"
_REMOTE_PREFIXES = (
    "data:",
    "http:",
    "https:",
    "//",
    "#",
    "mailto:",
    "tel:",
    "javascript:",
)
_URL = re.compile(r"url\(", re.IGNORECASE)
_IMPORT = re.compile(r"@import\b", re.IGNORECASE)


def _is_remote(value: str) -> bool:
    """Return whether a CSS value names a remote or non-file resource.

    Returns
    -------
    bool
        Whether the value starts with a remote prefix, case-insensitively.
    """
    return value.lower().startswith(_REMOTE_PREFIXES)


#: Elements whose ``href`` or ``src`` names a resource the page must ship.
_RESOURCE_TAGS = frozenset({
    "audio",
    "embed",
    "iframe",
    "img",
    "input",
    "link",
    "object",
    "script",
    "source",
    "track",
    "video",
})


class _AssetReferences(html.parser.HTMLParser):
    """Collect the root-relative ``src`` and ``href`` values of one document."""

    def __init__(self) -> None:
        """Start with no collected references."""
        super().__init__()
        self.references: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Record each root-relative resource the element references."""
        if tag.lower() not in _RESOURCE_TAGS:
            return
        for name, value in attrs:
            if name not in {"href", "src"} or not value:
                continue
            if _is_remote(value):
                continue
            self.references.append(value)


def _normalize(reference: str) -> str:
    """Return an archive-relative resource path without query or fragment.

    Dot segments are resolved as browser URL parsing resolves them, including
    the empty segments that ``posixpath.normpath`` would discard. A browser
    resolves ``/missing//../app.js`` to ``/missing/app.js``, so the scan must
    not treat it as the packaged ``app.js``.

    Returns
    -------
    str
        The path with any leading slash, query string and fragment removed.
    """
    path = reference.split("#", 1)[0].split("?", 1)[0]
    rooted = path.startswith("/")
    segments: list[str] = []
    for part in path.lstrip("/").split("/"):
        if part == ".":
            continue
        if part == "..":
            if segments and segments[-1] != "..":
                segments.pop()
            elif not rooted:
                segments.append(part)
            continue
        segments.append(part)
    return "/".join(segments)


def _quoted_end(text: str, start: int, quote: str) -> int:
    """Return the index of the closing quote, honouring backslash escapes.

    Returns
    -------
    int
        Index of the closing quote, or the text length when it is absent.
    """
    index = start
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == quote:
            return index
        index += 1
    return len(text)


def _skip_space(text: str, start: int) -> int:
    """Return the first non-space index at or after ``start``.

    Returns
    -------
    int
        The first index whose character is not whitespace.
    """
    while start < len(text) and text[start].isspace():
        start += 1
    return start


def _url_value(stylesheet: str, found: int) -> tuple[str, int] | None:
    """Read one ``url()`` value and the index after its closing delimiter.

    Returns
    -------
    tuple[str, int] | None
        The value and the next scan index, or ``None`` when the value is
        unterminated.
    """
    start = _skip_space(stylesheet, found + len("url("))
    if start < len(stylesheet) and stylesheet[start] in {'"', "'"}:
        quote = stylesheet[start]
        end = _quoted_end(stylesheet, start + 1, quote)
        return stylesheet[start + 1 : end], end + 1
    end = stylesheet.find(")", start)
    if end == -1:
        return None
    return stylesheet[start:end].strip(), end + 1


def _mask_css(stylesheet: str) -> str:
    """Return a same-length copy with comment and string contents blanked.

    A string or comment can contain text such as ``url(example.svg)`` that is
    displayed or ignored rather than loaded. Masking those regions before the
    scan keeps them from looking like references while preserving every index,
    so a ``url()`` name found in the copy can still be read from the original.

    Returns
    -------
    str
        The masked stylesheet, with newlines retained.
    """
    masked = list(stylesheet)
    index = 0
    while index < len(masked):
        if stylesheet.startswith("/*", index):
            end = stylesheet.find("*/", index + 2)
            end = len(stylesheet) if end == -1 else end + 2
        elif masked[index] in {'"', "'"}:
            end = min(
                _quoted_end(stylesheet, index + 1, masked[index]) + 1,
                len(stylesheet),
            )
        else:
            index += 1
            continue
        for position in range(index, end):
            if masked[position] != "\n":
                masked[position] = " "
        index = end
    return "".join(masked)


def _import_references(stylesheet: str, masked: str) -> list[str]:
    """Return local string-form ``@import`` targets.

    ``url(...)`` imports are collected by the ``url()`` scan, so only the
    quoted form is read here. Positions come from ``masked``, which keeps
    ``@import`` text inside comments and strings from matching.

    Returns
    -------
    list[str]
        Local import targets, with remote URLs removed.
    """
    references = []
    for match in _IMPORT.finditer(masked):
        start = _skip_space(stylesheet, match.end())
        if start >= len(stylesheet) or stylesheet[start] not in {'"', "'"}:
            continue
        quote = stylesheet[start]
        end = _quoted_end(stylesheet, start + 1, quote)
        value = stylesheet[start + 1 : end]
        if value and not _is_remote(value):
            references.append(value)
    return references


def css_references(stylesheet: str) -> list[str]:
    """Return every local ``url()`` or string ``@import`` reference.

    A quoted data URI may itself contain ``url(...)`` text, so the scan must
    consume a quoted value as one unit rather than matching parentheses inside
    it. CSS function names are case-insensitive, and text inside comments or
    strings is not a reference.

    Returns
    -------
    list[str]
        Local references only, with data URIs and remote URLs removed.
    """
    references = []
    index = 0
    masked = _mask_css(stylesheet)
    for match in _URL.finditer(masked):
        if match.start() < index:
            continue
        extracted = _url_value(stylesheet, match.start())
        if extracted is None:
            break
        value, index = extracted
        if value and not _is_remote(value):
            references.append(value)
    references.extend(_import_references(stylesheet, masked))
    return references


def referenced_assets(archive: Archive) -> list[str]:
    """Describe every local asset the packaged HTML or CSS references but lacks.

    Returns
    -------
    list[str]
        One message per missing referenced asset.
    """
    html_name = f"{archive.prefix}{WEB_DIRECTORY}/index.html"
    css_name = f"{archive.prefix}{WEB_DIRECTORY}/styles.css"
    document = archive.files.get(html_name, b"").decode("utf-8", errors="replace")
    parser = _AssetReferences()
    parser.feed(document)
    references = [_normalize(value) for value in parser.references]
    stylesheet = archive.files.get(css_name, b"").decode("utf-8", errors="replace")
    references.extend(_normalize(value) for value in css_references(stylesheet))
    problems = []
    for reference in references:
        if not reference:
            continue
        resolved = f"{archive.prefix}{WEB_DIRECTORY}/{reference}"
        if resolved not in archive.files:
            problems.append(f"{archive.label} references missing asset {reference}")
    return problems
