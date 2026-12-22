"""Prove that the favicon helpers reject damaged images, not just bad signatures."""

import pathlib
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


def _chunk(kind: bytes, body: bytes) -> bytes:
    """Encode one PNG chunk with a valid checksum.

    Returns
    -------
    bytes
        Length, type, body and checksum.
    """
    checksum = zlib.crc32(kind + body)
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", checksum)


def _pixel(*, colour: int = 6, rows: bytes = b"\x00" * 5) -> bytes:
    """Encode a one-pixel PNG whose chunks are individually valid.

    Returns
    -------
    bytes
        PNG file contents.
    """
    header = struct.pack(">IIBBBBB", 1, 1, 8, colour, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + b"".join((
        _chunk(b"IHDR", header),
        _chunk(b"IDAT", zlib.compress(rows)),
        _chunk(b"IEND", b""),
    ))


def test_committed_icons_decode() -> None:
    """The helpers accept the favicons that Ishiban serves."""
    assert png_size(_PNG) == (180, 180), "Decode the PNG favicon."
    assert ico_sizes(_ICO) == [(16, 16), (32, 32), (48, 48)], "Decode the ICO."
    assert png_size(_pixel()) == (1, 1), "The synthetic control must be valid."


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
    with pytest.raises(ValueError, match=r"PNG|ICO"):
        decode(image[:length])


@settings(max_examples=60, deadline=None)
@given(position=st.integers(0, len(_PNG) - 1), flip=st.integers(1, 255))
def test_any_changed_byte_is_rejected(position: int, flip: int) -> None:
    """Checksums expose a change to any single byte."""
    damaged = bytearray(_PNG)
    damaged[position] ^= flip
    with pytest.raises(ValueError, match="PNG"):
        png_size(bytes(damaged))


@pytest.mark.parametrize(
    "image",
    [
        _pixel(colour=2),
        _pixel(rows=b"\x00" * 4),
        _pixel(rows=b"\x05" + b"\x00" * 4),
    ],
    ids=["format", "missing-pixels", "row-filter"],
)
def test_wrong_pixels_are_rejected_despite_valid_checksums(image: bytes) -> None:
    """Valid checksums do not excuse unusable pixel data."""
    with pytest.raises(ValueError, match="PNG"):
        png_size(image)


def test_directory_must_match_its_image() -> None:
    """An ICO cannot advertise a size that its image does not have."""
    mislabelled = bytearray(_ICO)
    mislabelled[6] = 24
    with pytest.raises(ValueError, match="ICO"):
        ico_sizes(bytes(mislabelled))
