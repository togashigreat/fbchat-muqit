"""Read a caller-supplied media source into bytes.

The public API accepts the shapes a Python caller naturally has: raw bytes, a
file-like object, or a filesystem path.  Everything is normalised here so the
rest of the media layer only ever sees ``bytes``.

This implementation holds the whole blob in memory, so there is an explicit
limit rather than an allocation that fails unpredictably.  The reference streams
uploads; raising the limit is a later optimisation, not a behaviour change.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO, Union

from .errors import MediaTooLargeError

__all__ = ["MAX_MEDIA_BYTES", "MediaSource", "read_media_source"]

#: Largest blob this implementation will hold in memory.
MAX_MEDIA_BYTES = 16 * 1024 * 1024

#: Anything a caller may pass where media bytes are expected.
MediaSource = Union[bytes, bytearray, memoryview, str, os.PathLike, BinaryIO]


def read_media_source(source: MediaSource) -> bytes:
    """Return the bytes of ``source``, or raise.

    A path is opened in binary mode; a file-like object is read from its current
    position to EOF and is **not** closed (the caller owns it).
    """
    if isinstance(source, bytes):
        data = source
    elif isinstance(source, (bytearray, memoryview)):
        data = bytes(source)
    elif isinstance(source, (str, os.PathLike)):
        path = Path(source).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"media source is not a file: {path}")
        if path.stat().st_size > MAX_MEDIA_BYTES:
            raise MediaTooLargeError(
                f"media source is larger than {MAX_MEDIA_BYTES} bytes"
            )
        data = path.read_bytes()
    elif hasattr(source, "read"):
        data = source.read(MAX_MEDIA_BYTES + 1)
        if not isinstance(data, bytes):
            raise TypeError("media source must yield bytes")
    else:
        raise TypeError(f"unsupported media source type: {type(source).__name__}")
    if len(data) > MAX_MEDIA_BYTES:
        raise MediaTooLargeError(f"media is larger than {MAX_MEDIA_BYTES} bytes")
    if not data:
        raise ValueError("media source is empty")
    return data
