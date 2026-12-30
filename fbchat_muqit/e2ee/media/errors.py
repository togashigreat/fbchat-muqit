"""Structured failures for the media layer.

Every error is a :class:`MediaError`, so a caller can catch the whole layer with
one clause, and each failure that a caller might act on differently has its own
class.  The three integrity failures are deliberately distinct: they mean
different things (wrong blob, tampered ciphertext, corrupted plaintext) and a
retry policy that treats them the same would be wrong.
"""
from __future__ import annotations

__all__ = [
    "MediaError",
    "MediaCryptoError",
    "MediaKeyError",
    "MediaTooShortError",
    "MediaTooLargeError",
    "InvalidMediaEncSha256",
    "InvalidMediaMac",
    "InvalidMediaSha256",
    "MediaContainerError",
    "MediaConnectionError",
    "MediaUploadError",
    "MediaDownloadError",
    "MediaHTTPError",
]


class MediaError(Exception):
    """Base class for every media-layer failure."""


class MediaCryptoError(MediaError):
    """The media key, ciphertext or padding is unusable."""


class MediaKeyError(MediaCryptoError):
    """The media key is not 32 bytes.

    The reference derives 112 bytes of key material from a 32-byte input; any
    other length produces a silently different key schedule, so it is rejected
    before use rather than after a confusing decryption failure.
    """


class MediaTooShortError(MediaCryptoError):
    """The downloaded blob is not longer than its 10-byte MAC."""


class MediaTooLargeError(MediaError):
    """The media exceeds this implementation's in-memory limit.

    The reference streams uploads; this client reads a whole blob into memory,
    so the limit is explicit rather than an out-of-memory failure at the point
    of encryption.
    """


class InvalidMediaEncSha256(MediaCryptoError):
    """The blob's SHA-256 does not match ``FileEncSHA256``.

    Raised before the MAC is checked: the bytes are not the bytes that were
    uploaded, so there is nothing to authenticate.
    """


class InvalidMediaMac(MediaCryptoError):
    """The HMAC over ``iv || ciphertext`` does not verify.

    The blob is authentic-encrypted only by this truncated MAC; a mismatch means
    the ciphertext was altered or the key is wrong.
    """


class InvalidMediaSha256(MediaCryptoError):
    """The decrypted plaintext's SHA-256 does not match ``FileSHA256``."""


class MediaContainerError(MediaError):
    """A ``WAMediaTransport`` is missing a field a descriptor needs.

    Distinct from a crypto failure: the bytes were fine, the message was not
    usable.  It is a *receive* problem (the sender produced an incomplete
    transport) and cannot be fixed by retrying.
    """


class MediaConnectionError(MediaError):
    """The ``w:m`` media-connection IQ was malformed or unusable."""


class MediaUploadError(MediaError):
    """The upload request failed or its response was unusable."""


class MediaDownloadError(MediaError):
    """Every media host failed for a download."""


class MediaHTTPError(MediaError):
    """A media host answered with an unexpected status code."""

    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"media host returned HTTP {status} for {url}")
        self.status = status
        self.url = url
