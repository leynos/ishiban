"""Decode the served favicons far enough to prove that they are complete.

``tests/test_api.py`` uses these helpers for the PNG favicon and for each PNG
inside the ICO favicon. They accept only the format those files use: 8-bit
RGBA without interlacing. They are not a general image library.
"""

import itertools
import struct
import zlib

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RGBA_FORMAT = [8, 6, 0, 0, 0]
_KNOWN_CRITICAL = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND"})
_ANCILLARY_BIT = 0x20
_LAST_FILTER = 4


def _require(condition: object, message: str) -> None:
    """Reject an image that breaks one stated rule.

    Raises
    ------
    ValueError
        If ``condition`` is false, with ``message`` naming the broken rule.
    """
    if not condition:
        raise ValueError(message)


def _unpack(layout: str, data: bytes, offset: int, subject: str) -> tuple[int, ...]:
    """Read fixed-width integers that must lie inside the file.

    Returns
    -------
    tuple[int, ...]
        Decoded values.
    """
    end = offset + struct.calcsize(layout)
    _require(end <= len(data), f"Truncated {subject}.")
    return struct.unpack(layout, data[offset:end])


def _chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """Split a PNG into chunks that a decoder must understand or may skip.

    Returns
    -------
    list[tuple[bytes, bytes]]
        Chunk types and bodies in file order.
    """
    _require(data.startswith(_SIGNATURE), "Missing PNG signature.")
    chunks: list[tuple[bytes, bytes]] = []
    offset = len(_SIGNATURE)
    while offset < len(data):
        (length,) = _unpack(">I", data, offset, "PNG chunk")
        body_end = offset + 8 + length
        (checksum,) = _unpack(">I", data, body_end, "PNG chunk")
        kind, body = data[offset + 4 : offset + 8], data[offset + 8 : body_end]
        _require(zlib.crc32(kind + body) == checksum, "Corrupt PNG chunk.")
        _require(kind.isalpha(), "Invalid PNG chunk type.")
        is_skippable = kind[0] & _ANCILLARY_BIT
        _require(is_skippable or kind in _KNOWN_CRITICAL, "Unknown critical PNG chunk.")
        chunks.append((kind, body))
        offset = body_end + 4
    return chunks


def _check_order(kinds: list[bytes]) -> None:
    """Require one header, one unbroken run of pixels and one final end chunk."""
    _require(kinds[:1] == [b"IHDR"], "Missing PNG header.")
    _require(kinds[-1] == b"IEND", "Missing PNG end.")
    for kind in (b"IHDR", b"IEND"):
        _require(kinds.count(kind) == 1, "Repeated PNG header or end.")
    runs = [kind for kind, _ in itertools.groupby(kinds)]
    _require(runs.count(b"IDAT") == 1, "PNG pixels are missing or split.")
    palettes = kinds.count(b"PLTE")
    early_palettes = kinds[: kinds.index(b"IDAT")].count(b"PLTE")
    _require(palettes == early_palettes <= 1, "Misplaced PNG palette.")


def _check_rows(compressed: bytes, width: int, height: int) -> None:
    """Require every RGBA row, each starting with a defined filter.

    Raises
    ------
    ValueError
        If the pixel data does not decompress to the declared image.
    """
    stream = zlib.decompressobj()
    try:
        rows = stream.decompress(compressed)
    except zlib.error as error:
        message = "Unreadable PNG pixels."
        raise ValueError(message) from error
    is_whole = stream.eof and not stream.unused_data
    _require(is_whole, "Incomplete or trailing PNG pixels.")
    stride = width * 4 + 1
    _require(len(rows) == stride * height, "Unexpected PNG pixel count.")
    _require(max(rows[::stride]) <= _LAST_FILTER, "Unknown PNG row filter.")


def png_size(data: bytes) -> tuple[int, int]:
    """Return a PNG's size after checking all of its pixel rows.

    An image that is truncated, corrupt or not 8-bit RGBA raises
    ``ValueError`` naming the first broken rule.

    Returns
    -------
    tuple[int, int]
        Width and height in pixels.

    Examples
    --------
    >>> png_size(pathlib.Path("src/favicon.png").read_bytes())
    (180, 180)
    """
    chunks = _chunks(data)
    _check_order([kind for kind, _ in chunks])
    width, height, *layout = _unpack(">IIBBBBB", chunks[0][1], 0, "PNG header")
    _require(layout == _RGBA_FORMAT, "Unexpected PNG format.")
    _require(width and height, "Empty PNG.")
    pixels = b"".join(body for kind, body in chunks if kind == b"IDAT")
    _check_rows(pixels, width, height)
    return width, height


def _entry_size(data: bytes, start: int) -> tuple[int, int]:
    """Decode the image that one ICO directory entry describes.

    Returns
    -------
    tuple[int, int]
        Width and height in pixels.
    """
    width, height, *_, length, offset = _unpack(
        "<BBBBHHII", data, start, "ICO directory"
    )
    _require(offset + length <= len(data), "Truncated ICO image.")
    size = png_size(data[offset : offset + length])
    # One byte cannot hold 256, so the format stores that size as zero.
    declared = (width or 256, height or 256)
    _require(size == declared, "ICO directory disagrees with its image.")
    return size


def ico_sizes(data: bytes) -> list[tuple[int, int]]:
    """Return the size of each PNG in an ICO after decoding it.

    A malformed directory, a corrupt entry or a size that differs from its
    image raises ``ValueError`` naming the first broken rule.

    Returns
    -------
    list[tuple[int, int]]
        Sizes in directory order.

    Examples
    --------
    >>> ico_sizes(pathlib.Path("src/favicon.ico").read_bytes())
    [(16, 16), (32, 32), (48, 48)]
    """
    reserved, kind, count = _unpack("<HHH", data, 0, "ICO header")
    _require((reserved, kind) == (0, 1), "Missing ICO signature.")
    return [_entry_size(data, 6 + 16 * index) for index in range(count)]
