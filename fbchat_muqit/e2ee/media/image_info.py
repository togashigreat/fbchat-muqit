"""Read pixel dimensions from an image header.

Messenger requires non-empty ``width`` and ``height`` in an image transport, and
this library has no image codec dependency.  Rather than add one (or invent
dimensions), the few bytes that carry the size are parsed here for the four
formats Messenger accepts.

Only the header is read; nothing is decoded.  An unrecognised format raises
:class:`ImageInfoError` instead of guessing, because a wrong size is worse than
a refused send.
"""
from __future__ import annotations

import struct

from puremagic import from_string

__all__ = ["ImageInfo", "ImageInfoError", "image_dimensions", "guess_image_mimetype"]

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SUPPORTED_IMAGE_MIMETYPES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp"}
)


class ImageInfoError(ValueError):
    """The image header could not be read or the format is unsupported."""


def _png(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise ImageInfoError("truncated PNG header")
    return struct.unpack(">II", data[16:24])


def _gif(data: bytes) -> tuple[int, int]:
    if len(data) < 10:
        raise ImageInfoError("truncated GIF header")
    return struct.unpack("<HH", data[6:10])


def _jpeg(data: bytes) -> tuple[int, int]:
    """Walk JPEG segments to the first Start-Of-Frame marker."""
    index = 2
    length = len(data)
    while index + 9 < length:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > length:
            break
        segment_length = struct.unpack(">H", data[index + 2:index + 4])[0]
        # SOF0..SOF15 except DHT(C4), JPG(C8) and DAC(CC) carry the size.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if index + 9 > length:
                break
            height, width = struct.unpack(">HH", data[index + 5:index + 9])
            if width and height:
                return width, height
            raise ImageInfoError("JPEG frame header has a zero dimension")
        index += 2 + segment_length
    raise ImageInfoError("JPEG carries no readable frame header")


def _webp(data: bytes) -> tuple[int, int]:
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ImageInfoError("truncated WebP header")
    chunk = data[12:16]
    if chunk == b"VP8 ":
        # Lossy: 3-byte frame tag, then the 3-byte start code, then 14-bit size.
        if data[23:26] != b"\x9d\x01\x2a":
            raise ImageInfoError("unexpected VP8 start code")
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    if chunk == b"VP8L":
        if data[20] != 0x2F:
            raise ImageInfoError("unexpected VP8L signature")
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    raise ImageInfoError(f"unsupported WebP chunk {chunk!r}")


def image_dimensions(data: bytes) -> tuple[int, int]:
    """Return ``(width, height)`` for PNG, GIF, JPEG or WebP bytes."""
    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    if data.startswith(PNG_SIGNATURE):
        width, height = _png(data)
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        width, height = _gif(data)
    elif data.startswith(b"\xff\xd8"):
        width, height = _jpeg(data)
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        width, height = _webp(data)
    else:
        raise ImageInfoError("unsupported or unrecognised image format")
    if width <= 0 or height <= 0:
        raise ImageInfoError("image reports a zero dimension")
    return width, height


def guess_image_mimetype(data: bytes) -> str:
    """The MIME type for a recognised image header, detected via puremagic."""
    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    try:
        mimetype = from_string(data, True)
    except Exception as exc:
        raise ImageInfoError("unsupported or unrecognised image format") from exc
    if not isinstance(mimetype, str) or not mimetype:
        raise ImageInfoError("unsupported or unrecognised image format")
    mimetype = mimetype.lower()
    if mimetype not in _SUPPORTED_IMAGE_MIMETYPES:
        raise ImageInfoError(f"unsupported image format {mimetype!r}")
    return mimetype
