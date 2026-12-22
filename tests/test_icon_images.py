"""Prove that the favicon helpers reject damaged images, not just bad signatures."""

import pathlib
import re
import struct
import typing as typ
import zlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from icon_images import ico_sizes, png_size

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
_PNG = (_SRC / "favicon.png").read_bytes()
_ICO = (_SRC / "favicon.ico").read_bytes()
_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, body: bytes) -> bytes:
    """Encode one PNG chunk with a valid checksum.

    Returns
    -------
    bytes
        Length, type, body and checksum.
    """
    checksum = zlib.crc32(kind + body)
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", checksum)


def _image(
    *,
    size: int = 1,
    layout: tuple[int, int, int] = (8, 6, 0),
    rows: bytes | None = None,
    extra: bytes = b"",
) -> bytes:
    """Encode a square PNG whose chunks are individually valid.

    ``layout`` holds the bit depth, colour type and interlace method, and
    ``extra`` is inserted after the header.

    Returns
    -------
    bytes
        PNG file contents.
    """
    depth, colour, interlace = layout
    header = struct.pack(">IIBBBBB", size, size, depth, colour, 0, 0, interlace)
    pixels = bytes(size * (size * 4 + 1)) if rows is None else rows
    return b"".join((
        _SIGNATURE,
        _chunk(b"IHDR", header),
        extra,
        _chunk(b"IDAT", zlib.compress(pixels)),
        _chunk(b"IEND", b""),
    ))


def test_committed_icons_decode() -> None:
    """The helpers accept the favicons that Ishiban serves."""
    assert png_size(_PNG) == (180, 180), "Decode the PNG favicon."
    assert ico_sizes(_ICO) == [(16, 16), (32, 32), (48, 48)], "Decode the ICO."
    assert png_size(_image()) == (1, 1), "The synthetic control must be valid."


@settings(max_examples=60, deadline=None)
@given(data=st.data())
@pytest.mark.parametrize(
    ("decode", "image"), [(png_size, _PNG), (ico_sizes, _ICO)], ids=["png", "ico"]
)
def test_any_truncation_is_rejected(
    decode: cabc.Callable[[bytes], object], image: bytes, data: st.DataObject
) -> None:
    """No proper prefix of a favicon passes as a complete image."""
    length = data.draw(st.integers(min_value=0, max_value=len(image) - 1))
    with pytest.raises(ValueError, match=r"Truncated|Missing"):
        decode(image[:length])


@settings(max_examples=60, deadline=None)
@given(position=st.integers(0, len(_PNG) - 1), flip=st.integers(1, 255))
def test_any_changed_byte_is_rejected(position: int, flip: int) -> None:
    """Checksums expose a change to any single byte."""
    damaged = bytearray(_PNG)
    damaged[position] ^= flip
    with pytest.raises(ValueError, match=r"Corrupt|Truncated|Missing PNG signature"):
        png_size(bytes(damaged))


_HEADER = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
_PIXELS = zlib.compress(bytes(5))
_START = _chunk(b"IDAT", _PIXELS[:4])
_REST = _chunk(b"IDAT", _PIXELS[4:])
_START_AND_REST = _chunk(b"IDAT", _PIXELS)
_PALETTE = _chunk(b"PLTE", bytes(3))
_NOTE = _chunk(b"abCd", b"note")
_END = _chunk(b"IEND", b"")


@pytest.mark.parametrize(
    "chunks",
    [
        (_HEADER, _START, _REST, _END),
        (_HEADER, _NOTE, _PALETTE, _START, _REST, _NOTE, _END),
    ],
    ids=["split-pixels", "surrounding-chunks"],
)
def test_permitted_chunk_order_is_accepted(chunks: tuple[bytes, ...]) -> None:
    """Pixels may span consecutive chunks, with metadata outside the run."""
    assert png_size(_SIGNATURE + b"".join(chunks)) == (1, 1), "Decode a valid order."


@pytest.mark.parametrize(
    ("chunks", "reason"),
    [
        ((), "Missing PNG header"),
        ((_START, _REST, _END), "Missing PNG header"),
        ((_HEADER, _START, _REST), "Missing PNG end"),
        ((_HEADER, _HEADER, _START, _REST, _END), "Repeated PNG header or end"),
        ((_HEADER, _START, _REST, _END, _END), "Repeated PNG header or end"),
        ((_HEADER, _START, _END, _REST, _END), "Repeated PNG header or end"),
        ((_HEADER, _END), "PNG pixels are missing or split"),
        ((_HEADER, _START, _NOTE, _REST, _END), "PNG pixels are missing or split"),
        ((_HEADER, _START, _REST, _PALETTE, _END), "Misplaced PNG palette"),
        ((_HEADER, _PALETTE, _PALETTE, _START, _REST, _END), "Misplaced PNG palette"),
        ((_HEADER, _START, _END), "Incomplete or trailing PNG pixels"),
        ((_HEADER, _START, _REST, _REST, _END), "Incomplete or trailing PNG pixels"),
    ],
    ids=[
        "no-chunks",
        "no-header",
        "no-end",
        "two-headers",
        "two-ends",
        "early-end",
        "no-pixels",
        "split-run",
        "late-palette",
        "two-palettes",
        "incomplete-stream",
        "trailing-stream",
    ],
)
def test_wrong_chunk_order_is_rejected(chunks: tuple[bytes, ...], reason: str) -> None:
    """Individually valid chunks do not make a valid image in any order."""
    with pytest.raises(ValueError, match=reason):
        png_size(_SIGNATURE + b"".join(chunks))


# One letter per chunk keeps the permitted order readable as a pattern.
_LETTERS = {
    "H": _HEADER,
    "P": _PALETTE,
    "D": _chunk(b"IDAT", b""),
    "E": _END,
    "x": _NOTE,
}
_ORDER = re.compile(r"Hx*(Px*)?D+x*E")


@settings(max_examples=300, deadline=None)
@given(
    order=st.one_of(
        st.from_regex(_ORDER, fullmatch=True),
        st.text(alphabet="HPDEx", max_size=8),
        st.permutations("HPDDxE").map("".join),
    )
)
def test_chunk_order_matches_the_permitted_pattern(order: str) -> None:
    """Every generated order is accepted exactly when the pattern permits it."""
    # The first pixel chunk carries the whole stream, so only order can fail.
    chunks = order.replace("D", "F", 1)
    pixels = _LETTERS | {"F": _START_AND_REST}
    image = _SIGNATURE + b"".join(pixels[letter] for letter in chunks)
    if _ORDER.fullmatch(order):
        assert png_size(image) == (1, 1), "Accept a permitted order."
    else:
        with pytest.raises(ValueError, match="PNG"):
            png_size(image)


@settings(max_examples=100, deadline=None)
@given(
    filters=st.one_of(
        st.lists(st.integers(0, 4), min_size=1, max_size=6),
        st.lists(st.integers(0, 255), min_size=1, max_size=6),
    )
)
def test_every_row_needs_a_defined_filter(filters: list[int]) -> None:
    """One undefined filter in any row makes the image unusable."""
    size = len(filters)
    rows = b"".join(bytes([value]) + b"\xff" * size * 4 for value in filters)
    image = _image(size=size, rows=rows)
    if max(filters) <= 4:
        assert png_size(image) == (size, size), "Accept filters 0 to 4."
    else:
        with pytest.raises(ValueError, match="Unknown PNG row filter"):
            png_size(image)


def _icon(image: bytes, width: int, height: int) -> bytes:
    """Wrap one PNG in an ICO that declares the given size bytes.

    Returns
    -------
    bytes
        ICO file contents.
    """
    entry = struct.pack("<BBBBHHII", width, height, 0, 0, 1, 32, len(image), 22)
    return struct.pack("<HHH", 0, 1, 1) + entry + image


_SIZED_IMAGES = {size: _image(size=size) for size in (1, 16, 255, 256)}


@settings(max_examples=200, deadline=None)
@given(data=st.data(), size=st.sampled_from(sorted(_SIZED_IMAGES)))
def test_directory_size_must_match_with_zero_as_256(
    data: st.DataObject, size: int
) -> None:
    """A size byte is accepted only for its image, and zero means 256."""
    stored = size % 256
    byte = st.one_of(st.just(stored), st.just(0), st.integers(0, 255))
    width, height = data.draw(byte, label="width"), data.draw(byte, label="height")
    icon = _icon(_SIZED_IMAGES[size], width, height)
    if (width, height) == (stored, stored):
        assert ico_sizes(icon) == [(size, size)], "Accept the image's own size."
    else:
        with pytest.raises(ValueError, match="ICO directory disagrees"):
            ico_sizes(icon)


@pytest.mark.parametrize("kind", [b"IHDR", b"IDAT", b"IEND"])
def test_wrong_checksum_is_rejected_in_every_chunk(kind: bytes) -> None:
    """Each chunk's own checksum is compared."""
    image = bytearray(_image())
    start = image.index(kind)
    (length,) = struct.unpack_from(">I", image, start - 4)
    image[start + 4 + length] ^= 1
    with pytest.raises(ValueError, match="Corrupt PNG chunk"):
        png_size(bytes(image))


@pytest.mark.parametrize(
    ("image", "reason"),
    [
        (_image(layout=(16, 6, 0)), "Unexpected PNG format"),
        (_image(layout=(8, 2, 0)), "Unexpected PNG format"),
        (_image(layout=(8, 6, 1)), "Unexpected PNG format"),
        (_image(size=0), "Empty PNG"),
        (_image(rows=b"\x00" * 4), "Unexpected PNG pixel count"),
        (_image(rows=bytes(10)), "Unexpected PNG pixel count"),
        (_image(rows=b"\x05" + b"\x00" * 4), "Unknown PNG row filter"),
        (_image(size=2, rows=bytes(9) + b"\x05" + bytes(8)), "Unknown PNG row filter"),
        (_image(extra=_chunk(b"ABCD", b"")), "Unknown critical PNG chunk"),
        (_image(extra=_chunk(b"a1Cd", b"")), "Invalid PNG chunk type"),
        (_image(extra=_chunk(b"IDAT", b"junk")), "Unreadable PNG pixels"),
    ],
    ids=[
        "depth",
        "colour",
        "interlace",
        "empty",
        "missing-pixels",
        "extra-pixels",
        "row-filter",
        "later-row-filter",
        "critical-chunk",
        "chunk-type",
        "compression",
    ],
)
def test_unusable_image_is_rejected_despite_valid_checksums(
    image: bytes, reason: str
) -> None:
    """Valid checksums do not excuse an image that decoders must refuse."""
    with pytest.raises(ValueError, match=reason):
        png_size(image)


@pytest.mark.parametrize(
    ("position", "reason"),
    [
        (0, "Missing ICO signature"),
        (2, "Missing ICO signature"),
        (6, "ICO directory disagrees"),
        (7, "ICO directory disagrees"),
        (6 + 2 * 16 + 8, "Truncated ICO image"),
    ],
    ids=["reserved", "type", "width", "height", "length-past-end"],
)
def test_directory_must_describe_its_images(position: int, reason: str) -> None:
    """An ICO cannot misstate its type, or an image's size or extent."""
    altered = bytearray(_ICO)
    altered[position] += 1
    with pytest.raises(ValueError, match=reason):
        ico_sizes(bytes(altered))
