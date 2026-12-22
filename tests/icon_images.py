"""Decode the served favicons far enough to prove that they are complete.

``tests/test_api.py`` uses these helpers for the PNG favicon and for each PNG
inside the ICO favicon. They accept only the format those files use: 8-bit
RGBA without interlacing. They are not a general image library.
"""

import struct
import zlib

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RGBA_FORMAT = (8, 6, 0, 0, 0)
_LAST_FILTER = 4


def _chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """Split a PNG into chunks, checking every length and checksum.

    Returns
    -------
    list[tuple[bytes, bytes]]
        Chunk types and bodies in file order.

    Raises
    ------
    ValueError
        If the signature, a length or a checksum is wrong.
    """
    if not data.startswith(_SIGNATURE):
        message = "Missing PNG signature."
        raise ValueError(message)
    chunks: list[tuple[bytes, bytes]] = []
    offset = len(_SIGNATURE)
    while offset < len(data):
        try:
            length, kind = struct.unpack_from(">I4s", data, offset)
            body = data[offset + 8 : offset + 8 + length]
            (checksum,) = struct.unpack_from(">I", data, offset + 8 + length)
        except struct.error as error:
            message = "Truncated PNG chunk."
            raise ValueError(message) from error
        if zlib.crc32(kind + body) != checksum:
            message = "Corrupt PNG chunk."
            raise ValueError(message)
        chunks.append((kind, body))
        offset += length + 12
    return chunks


def png_size(data: bytes) -> tuple[int, int]:
    """Return a PNG's size after checking all of its pixel rows.

    Returns
    -------
    tuple[int, int]
        Width and height in pixels.

    Raises
    ------
    ValueError
        If the image is truncated, corrupt or not 8-bit RGBA.

    Examples
    --------
    >>> png_size(pathlib.Path("src/favicon.png").read_bytes())
    (180, 180)
    """
    chunks = _chunks(data)
    kinds = [kind for kind, _ in chunks]
    if kinds[:1] != [b"IHDR"] or kinds[-1] != b"IEND":
        message = "Incomplete PNG."
        raise ValueError(message)
    try:
        width, height, *layout = struct.unpack(">IIBBBBB", chunks[0][1])
        rows = zlib.decompress(
            b"".join(body for kind, body in chunks if kind == b"IDAT")
        )
    except (struct.error, zlib.error) as error:
        message = "Unreadable PNG data."
        raise ValueError(message) from error
    stride = width * 4 + 1
    if tuple(layout) != _RGBA_FORMAT or len(rows) != stride * height:
        message = "Unexpected PNG format or pixel count."
        raise ValueError(message)
    if any(row_filter > _LAST_FILTER for row_filter in rows[::stride]):
        message = "Unknown PNG row filter."
        raise ValueError(message)
    return width, height


def ico_sizes(data: bytes) -> list[tuple[int, int]]:
    """Return the size of each PNG in an ICO after decoding it.

    Returns
    -------
    list[tuple[int, int]]
        Sizes in directory order.

    Raises
    ------
    ValueError
        If the directory is malformed, an entry is corrupt, or its declared
        size differs from its image.

    Examples
    --------
    >>> ico_sizes(pathlib.Path("src/favicon.ico").read_bytes())
    [(16, 16), (32, 32), (48, 48)]
    """
    sizes: list[tuple[int, int]] = []
    try:
        reserved, kind, count = struct.unpack_from("<HHH", data)
        entries = [
            struct.unpack_from("<BBBBHHII", data, 6 + 16 * index)
            for index in range(count)
        ]
    except struct.error as error:
        message = "Truncated ICO directory."
        raise ValueError(message) from error
    if (reserved, kind) != (0, 1):
        message = "Missing ICO signature."
        raise ValueError(message)
    for width, height, *_, length, offset in entries:
        size = png_size(data[offset : offset + length])
        if size != (width, height):
            message = "ICO directory disagrees with its image."
            raise ValueError(message)
        sizes.append(size)
    return sizes
