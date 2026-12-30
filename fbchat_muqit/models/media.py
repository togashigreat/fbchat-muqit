"""Public descriptors for encrypted media.

A descriptor is data about an encrypted blob: where it lives, how large it is,
which key decrypts it and which hashes verify it.  It deliberately holds no
bytes, no protobuf message and no connection.  Fetching the blob is an explicit,
separate call (``client.messenger.download_media(message)``) that inspects the message's
attachment; receiving a message never downloads anything.

The media key is redacted from ``repr()`` because a repr reaches places a value
should not: exception tracebacks, debug log lines, pytest assertion failures and
telemetry.  It remains readable as an attribute and is still present when the
model is inspected programmatically.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from msgspec import Struct

__all__ = ["MediaDescriptor", "ThumbnailDescriptor"]


def _require_bytes(value: object, name: str) -> None:
    if not isinstance(value, bytes):
        raise TypeError(f"{name} must be bytes")


class MediaDescriptor(Struct, frozen=True):
    """Everything needed to fetch and decrypt one encrypted media blob."""

    direct_path: str
    """The host-relative path Messenger returned for the blob."""

    file_sha256: bytes
    """SHA-256 of the *plaintext* file.  Verified after decryption."""

    file_enc_sha256: bytes
    """SHA-256 of the *ciphertext* as stored on the media host."""

    file_length: int
    """Length of the plaintext file in bytes."""

    mimetype: str
    """The MIME type the sender declared, e.g. ``image/jpeg``."""

    media_key: bytes
    """The 32-byte media key.  Expanded with HKDF into AES key, IV and MAC key."""

    object_id: Optional[str] = None
    """The media host's object id, when the upload response carried one."""

    media_key_timestamp: Optional[int] = None
    """Unix seconds the sender attached to the key."""

    sent_at: Optional[datetime] = None
    """When the media was sent, in UTC, when the payload carried a timestamp."""

    def __post_init__(self) -> None:
        if not isinstance(self.direct_path, str):
            raise TypeError("direct_path must be a str")
        _require_bytes(self.file_sha256, "file_sha256")
        _require_bytes(self.file_enc_sha256, "file_enc_sha256")
        _require_bytes(self.media_key, "media_key")
        if isinstance(self.file_length, bool) or not isinstance(self.file_length, int):
            raise TypeError("file_length must be an int")
        if self.file_length < 0:
            raise ValueError("file_length must be non-negative")
        if not isinstance(self.mimetype, str):
            raise TypeError("mimetype must be a str")
        if self.object_id is not None and not isinstance(self.object_id, str):
            raise TypeError("object_id must be a str or None")
        if self.media_key_timestamp is not None:
            if isinstance(self.media_key_timestamp, bool) or not isinstance(
                self.media_key_timestamp, int
            ):
                raise TypeError("media_key_timestamp must be an int or None")
        if self.sent_at is not None and not isinstance(self.sent_at, datetime):
            raise TypeError("sent_at must be a datetime or None")

    def __repr__(self) -> str:
        return (
            "MediaDescriptor("
            f"direct_path={self.direct_path!r}, "
            f"file_length={self.file_length!r}, "
            f"mimetype={self.mimetype!r}, "
            f"object_id={self.object_id!r}, "
            f"media_key_timestamp={self.media_key_timestamp!r}, "
            f"sent_at={self.sent_at!r})"
        )


class ThumbnailDescriptor(Struct, frozen=True):
    """A thumbnail attached to an encrypted media transport."""

    width: int
    """Thumbnail width in pixels."""

    height: int
    """Thumbnail height in pixels."""

    jpeg_thumbnail: Optional[bytes] = None
    """Inline JPEG bytes, when the sender included them."""

    downloadable: Optional[MediaDescriptor] = None
    """A separately uploaded thumbnail blob, when the sender used one."""

    def __post_init__(self) -> None:
        for name in ("width", "height"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an int")
            if value < 0:
                raise ValueError(f"{name} must be non-negative")
        if self.jpeg_thumbnail is not None:
            _require_bytes(self.jpeg_thumbnail, "jpeg_thumbnail")
        if self.downloadable is not None and not isinstance(
            self.downloadable, MediaDescriptor
        ):
            raise TypeError("downloadable must be a MediaDescriptor or None")

    @property
    def present(self) -> bool:
        """True when the descriptor carries at least one usable thumbnail."""
        return bool(self.jpeg_thumbnail) or self.downloadable is not None
