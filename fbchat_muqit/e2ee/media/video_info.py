"""Read duration and display dimensions from an MP4/MOV header.

Messenger needs `width`, `height` and `seconds` on a video message, and this
library has no video codec dependency.  Rather than make callers run `ffprobe`,
the few boxes that carry those values are parsed here — the same approach
`image_info.py` takes for PNG/GIF/JPEG/WebP.

Only the container is walked; no frame is decoded.  Anything that does not parse
raises :class:`VideoInfoError` rather than guessing, because a wrong dimension
produces a message a client refuses to render (the image milestone made that
concrete).

ISO base media file format, boxes of interest:

===================================  =========================================
``moov/mvhd``                        timescale + duration → seconds
``moov/trak/tkhd``                   display width/height, 16.16 fixed point
===================================  =========================================
"""
from __future__ import annotations

import struct

from puremagic import from_string

__all__ = ["VideoInfo", "VideoInfoError", "video_info", "guess_video_mimetype"]

#: Boxes that may contain other boxes and are worth descending into.
_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts"}


class VideoInfoError(ValueError):
    """The video container could not be read, or the format is unsupported."""


def _boxes(data: bytes, start: int, end: int):
    """Yield ``(type, body_start, box_end)`` for each box in ``[start, end)``."""
    offset = start
    while offset + 8 <= end:
        size = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        header = 8
        if size == 1:
            if offset + 16 > end:
                return
            size = struct.unpack(">Q", data[offset + 8:offset + 16])[0]
            header = 16
        elif size == 0:
            size = end - offset
        if size < header or offset + size > end:
            return
        yield kind, offset + header, offset + size
        offset += size


def _find(data: bytes, path: tuple[bytes, ...], start: int, end: int):
    """Return ``(body_start, box_end)`` for the first box matching ``path``."""
    for kind, body_start, box_end in _boxes(data, start, end):
        if kind != path[0]:
            continue
        if len(path) == 1:
            return body_start, box_end
        if kind in _CONTAINERS:
            found = _find(data, path[1:], body_start, box_end)
            if found is not None:
                return found
    return None


def _mvhd_duration(data: bytes, body_start: int, box_end: int) -> float:
    """Seconds from an ``mvhd`` box, honouring version 0 and 1 layouts."""
    if body_start + 4 > box_end:
        raise VideoInfoError("truncated mvhd")
    version = data[body_start]
    if version == 0:
        # version/flags(4) creation(4) modification(4) timescale(4) duration(4)
        if body_start + 20 > box_end:
            raise VideoInfoError("truncated mvhd v0")
        timescale, duration = struct.unpack(
            ">II", data[body_start + 12:body_start + 20]
        )
    elif version == 1:
        if body_start + 32 > box_end:
            raise VideoInfoError("truncated mvhd v1")
        timescale = struct.unpack(">I", data[body_start + 20:body_start + 24])[0]
        duration = struct.unpack(">Q", data[body_start + 24:body_start + 32])[0]
    else:
        raise VideoInfoError(f"unsupported mvhd version {version}")
    if not timescale:
        raise VideoInfoError("mvhd carries a zero timescale")
    return duration / timescale


def _tkhd_size(data: bytes, body_start: int, box_end: int) -> tuple[int, int]:
    """Display width/height from a ``tkhd`` box (16.16 fixed point)."""
    if body_start + 4 > box_end:
        raise VideoInfoError("truncated tkhd")
    version = data[body_start]
    # The trailing 8 bytes of the box are width then height, in both versions.
    if box_end - 8 < body_start:
        raise VideoInfoError("truncated tkhd")
    width_fixed, height_fixed = struct.unpack(">II", data[box_end - 8:box_end])
    width, height = width_fixed >> 16, height_fixed >> 16
    if version not in (0, 1):
        raise VideoInfoError(f"unsupported tkhd version {version}")
    return width, height


class VideoInfo(tuple):
    """``(width, height, seconds)`` with named accessors."""

    __slots__ = ()

    def __new__(cls, width: int, height: int, seconds: int) -> "VideoInfo":
        return super().__new__(cls, (width, height, seconds))

    @property
    def width(self) -> int:
        return self[0]

    @property
    def height(self) -> int:
        return self[1]

    @property
    def seconds(self) -> int:
        """Whole seconds, truncated — matching the reference's ``Duration / 1000``."""
        return self[2]

    def __repr__(self) -> str:
        return f"VideoInfo(width={self.width}, height={self.height}, seconds={self.seconds})"


def video_info(data: bytes) -> VideoInfo:
    """Return ``(width, height, seconds)`` for an MP4/MOV container.

    Raises :class:`VideoInfoError` when the file is not an ISO base media file,
    when ``moov`` is absent (a fragmented or streaming-only file), or when a
    required box is unreadable.  Callers that get this error should pass the
    values explicitly rather than let the library invent them.
    """
    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    if len(data) < 16:
        raise VideoInfoError("file is too short to be a video container")
    if data[4:8] != b"ftyp":
        raise VideoInfoError("not an ISO base media file (missing ftyp)")

    moov = _find(data, (b"moov",), 0, len(data))
    if moov is None:
        raise VideoInfoError("container has no moov box")
    moov_start, moov_end = moov

    mvhd = _find(data, (b"mvhd",), moov_start, moov_end)
    if mvhd is None:
        raise VideoInfoError("moov has no mvhd box")
    seconds = _mvhd_duration(data, *mvhd)

    tkhd = _find(data, (b"trak", b"tkhd"), moov_start, moov_end)
    if tkhd is None:
        raise VideoInfoError("moov has no trak/tkhd box")
    width, height = _tkhd_size(data, *tkhd)
    if width <= 0 or height <= 0:
        raise VideoInfoError("container reports a zero display dimension")

    return VideoInfo(width, height, int(seconds))


def guess_video_mimetype(data: bytes) -> str:
    """The MIME type for a recognised video container, detected via puremagic."""
    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    try:
        mimetype = from_string(data, True)
    except Exception as exc:
        raise VideoInfoError("not a recognised video container") from exc
    if not isinstance(mimetype, str) or not mimetype.startswith("video/"):
        raise VideoInfoError("not a recognised video container")
    return mimetype.lower()
