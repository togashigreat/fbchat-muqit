"""Media encryption, decryption and integrity verification.

This is the reference's ``Upload``/``downloadAndDecrypt``/``validateMedia``
expressed once, with no HTTP and no protobuf:

::

    expanded  = HKDF-SHA256(mediaKey, salt=nil, info=<MediaType>, 112)
    iv        = expanded[0:16]
    cipherKey = expanded[16:48]
    macKey    = expanded[48:80]
    refKey    = expanded[80:112]        (unused by this client)

    FileSHA256    = SHA256(plaintext)
    ciphertext    = AES-256-CBC(cipherKey, iv, plaintext)   # PKCS#7
    mac           = HMAC-SHA256(macKey, iv || ciphertext)[:10]
    uploadBody    = ciphertext || mac
    FileEncSHA256 = SHA256(uploadBody)

The block cipher comes from :mod:`fbchat_muqit.e2ee.signal.cipher`, which is a
port of the reference's ``cbcutil`` padding rules (always pad; lax unpad).  Media
and Signal bodies use identical padding, so sharing one implementation keeps a
security-sensitive unpadding routine from being written twice.

Nothing here logs a key or a plaintext.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from typing import Callable, Optional

from ..signal import cipher as _cbc
from ..signal.kdf import derive_secrets
from .errors import (
    InvalidMediaEncSha256,
    InvalidMediaMac,
    InvalidMediaSha256,
    MediaCryptoError,
    MediaKeyError,
    MediaTooShortError,
)
from .types import MediaType

__all__ = [
    "MEDIA_KEY_LENGTH",
    "MEDIA_HMAC_LENGTH",
    "MediaKeys",
    "EncryptedMedia",
    "derive_media_keys",
    "encrypt_media",
    "decrypt_media",
]

MEDIA_KEY_LENGTH = 32
MEDIA_HMAC_LENGTH = 10
_EXPANDED_LENGTH = 112


@dataclass(frozen=True, slots=True)
class MediaKeys:
    """The four keys expanded from one media key."""

    iv: bytes
    """16-byte CBC initialisation vector.  Also authenticated by the MAC."""

    cipher_key: bytes
    """32-byte AES-256 key."""

    mac_key: bytes
    """32-byte HMAC-SHA256 key."""

    ref_key: bytes = field(repr=False)
    """32-byte reference key.  Unused by this client; kept so the expansion is
    the reference's exact 112 bytes rather than a truncation."""


@dataclass(frozen=True, slots=True)
class EncryptedMedia:
    """One encrypted blob, ready to upload.

    ``body`` is ``ciphertext || mac`` — exactly the bytes that go on the wire.
    It is excluded from ``repr()`` because it is ciphertext of user content; the
    media key is excluded for the same reason as in
    :class:`~fbchat_muqit.models.media.MediaDescriptor`.
    """

    media_key: bytes = field(repr=False)
    """The 32-byte media key the receiver needs."""

    file_sha256: bytes
    """SHA-256 of the plaintext."""

    file_enc_sha256: bytes
    """SHA-256 of :attr:`body`."""

    file_length: int
    """Plaintext length in bytes."""

    body: bytes = field(repr=False)
    """``ciphertext || mac``."""


def _check_media_key(media_key: object) -> bytes:
    if not isinstance(media_key, bytes):
        raise MediaKeyError("media key must be bytes")
    if len(media_key) != MEDIA_KEY_LENGTH:
        raise MediaKeyError(
            f"media key must be {MEDIA_KEY_LENGTH} bytes, got {len(media_key)}"
        )
    return media_key


def derive_media_keys(media_key: bytes, media_type: MediaType) -> MediaKeys:
    """Expand a media key into the four keys the protocol uses."""
    key = _check_media_key(media_key)
    if not isinstance(media_type, MediaType):
        raise TypeError("media_type must be a MediaType")
    expanded = derive_secrets(key, None, media_type.value.encode("utf-8"), _EXPANDED_LENGTH)
    return MediaKeys(
        iv=expanded[0:16],
        cipher_key=expanded[16:48],
        mac_key=expanded[48:80],
        ref_key=expanded[80:112],
    )


def _mac(mac_key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
    return hmac.new(mac_key, iv + ciphertext, hashlib.sha256).digest()[:MEDIA_HMAC_LENGTH]


def encrypt_media(
    plaintext: bytes,
    media_type: MediaType,
    *,
    media_key: Optional[bytes] = None,
    rng: Callable[[int], bytes] = secrets.token_bytes,
) -> EncryptedMedia:
    """Encrypt ``plaintext`` and compute both hashes and the MAC.

    ``media_key`` and ``rng`` exist so tests can produce a deterministic vector;
    production callers pass neither.
    """
    if not isinstance(plaintext, bytes):
        raise TypeError("plaintext must be bytes")
    if not isinstance(media_type, MediaType):
        raise TypeError("media_type must be a MediaType")
    key = _check_media_key(media_key if media_key is not None else rng(MEDIA_KEY_LENGTH))
    keys = derive_media_keys(key, media_type)
    try:
        ciphertext = _cbc.encrypt(keys.cipher_key, keys.iv, plaintext)
    except ValueError as exc:  # pragma: no cover - key/iv lengths are derived
        raise MediaCryptoError("failed to encrypt media") from exc
    body = ciphertext + _mac(keys.mac_key, keys.iv, ciphertext)
    return EncryptedMedia(
        media_key=key,
        file_sha256=hashlib.sha256(plaintext).digest(),
        file_enc_sha256=hashlib.sha256(body).digest(),
        file_length=len(plaintext),
        body=body,
    )


def decrypt_media(
    body: bytes,
    *,
    media_key: bytes,
    media_type: MediaType,
    file_sha256: bytes,
    file_enc_sha256: bytes,
) -> bytes:
    """Verify and decrypt an uploaded blob.

    Checks run in the reference's order and each raises its own error:

    1. ``SHA256(body) == file_enc_sha256`` — the blob is the one that was
       uploaded;
    2. ``HMAC(macKey, iv || ciphertext)[:10]`` — the ciphertext is authentic;
    3. ``SHA256(plaintext) == file_sha256`` — the decryption produced the
       original bytes.

    A wrong key fails at step 2; a truncated or extended blob fails at step 1 or
    :class:`MediaTooShortError`.
    """
    if not isinstance(body, bytes):
        raise TypeError("body must be bytes")
    if not isinstance(media_type, MediaType):
        raise TypeError("media_type must be a MediaType")
    for value, name in (
        (file_sha256, "file_sha256"),
        (file_enc_sha256, "file_enc_sha256"),
    ):
        if not isinstance(value, bytes):
            raise TypeError(f"{name} must be bytes")
        if len(value) != 32:
            raise MediaCryptoError(f"{name} must be 32 bytes")
    key = _check_media_key(media_key)
    if len(body) <= MEDIA_HMAC_LENGTH:
        raise MediaTooShortError("media blob is not longer than its MAC")
    if hashlib.sha256(body).digest() != file_enc_sha256:
        raise InvalidMediaEncSha256("media blob does not match FileEncSHA256")
    ciphertext, mac = body[:-MEDIA_HMAC_LENGTH], body[-MEDIA_HMAC_LENGTH:]
    keys = derive_media_keys(key, media_type)
    if not hmac.compare_digest(_mac(keys.mac_key, keys.iv, ciphertext), mac):
        raise InvalidMediaMac("media MAC did not verify")
    try:
        plaintext = _cbc.decrypt(keys.cipher_key, keys.iv, ciphertext)
    except ValueError as exc:
        raise MediaCryptoError("failed to decrypt media") from exc
    if hashlib.sha256(plaintext).digest() != file_sha256:
        raise InvalidMediaSha256("decrypted media does not match FileSHA256")
    return plaintext
