"""Offline Noise XX handshake primitives; no socket or account access.

Implements the WhatsApp Noise handshake. The handshake's ``salt`` is the Noise
chaining key; transport framing is separate.
"""
from __future__ import annotations

import hashlib
import hmac

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from fbchat_muqit.e2ee.signal import curve

from .tokens import DICT_VERSION

NOISE_START_PATTERN = b"Noise_XX_25519_AESGCM_SHA256\x00\x00\x00\x00"
WA_CONN_HEADER = bytes((ord("W"), ord("A"), 6, DICT_VERSION))
_MAX_COUNTER = 1 << 32


class NoiseError(ValueError):
    """Invalid Noise material, state, or authenticated ciphertext."""


def _bytes(value: bytes, name: str, length: int | None = None) -> bytes:
    if not isinstance(value, bytes) or (length is not None and len(value) != length):
        raise NoiseError(f"{name} must be {length if length is not None else 'bytes'} bytes")
    return value


def initial_hash(pattern: bytes = NOISE_START_PATTERN) -> bytes:
    """Noise InitializeSymmetric: a 32-byte name is used directly."""
    pattern = _bytes(pattern, "protocol name")
    return pattern if len(pattern) == 32 else hashlib.sha256(pattern).digest()


def nonce(counter: int) -> bytes:
    """Eight zero bytes followed by a big-endian uint32, as in generateIV."""
    if not isinstance(counter, int) or not 0 <= counter < _MAX_COUNTER:
        raise NoiseError("Noise counter out of range")
    return b"\x00" * 8 + counter.to_bytes(4, "big")


def hkdf2(salt: bytes, data: bytes) -> tuple[bytes, bytes]:
    """HKDF-SHA256(data, salt, empty info): the first two 32-byte blocks."""
    salt = _bytes(salt, "chaining key", 32)
    data = _bytes(data, "input key material")
    prk = hmac.digest(salt, data, "sha256")
    first = hmac.digest(prk, b"\x01", "sha256")
    second = hmac.digest(prk, first + b"\x02", "sha256")
    return first, second


def dh(private_key: bytes, public_key: bytes) -> bytes:
    """Raw X25519 agreement through the existing Signal curve primitive."""
    _bytes(private_key, "private key", 32)
    _bytes(public_key, "public key", 32)
    return curve.agree(private_key, public_key)


class NoiseState:
    """Handshake hash, chaining key, cipher and nonce counter.

    The initial cipher uses the protocol hash as its key.
    Decrypt failure consumes its nonce but does not authenticate ciphertext.
    """

    def __init__(self, pattern: bytes = NOISE_START_PATTERN, header: bytes = WA_CONN_HEADER) -> None:
        self.hash = initial_hash(pattern)
        self.chaining_key = self.hash
        self.key = self.hash
        self.counter = 0
        self.authenticate(_bytes(header, "WA prologue"))

    def authenticate(self, data: bytes) -> None:
        self.hash = hashlib.sha256(self.hash + _bytes(data, "handshake data")).digest()

    def mix_key(self, data: bytes) -> None:
        chaining_key, key = hkdf2(self.chaining_key, data)
        self.chaining_key = chaining_key
        self.key = key
        self.counter = 0

    def mix_dh(self, private_key: bytes, public_key: bytes) -> None:
        self.mix_key(dh(private_key, public_key))

    def _next_nonce(self) -> bytes:
        result = nonce(self.counter)
        self.counter += 1
        return result

    def encrypt(self, plaintext: bytes) -> bytes:
        ciphertext = AESGCM(self.key).encrypt(self._next_nonce(), _bytes(plaintext, "plaintext"), self.hash)
        self.authenticate(ciphertext)
        return ciphertext

    def decrypt(self, ciphertext: bytes) -> bytes:
        ciphertext = _bytes(ciphertext, "ciphertext")
        try:
            plaintext = AESGCM(self.key).decrypt(self._next_nonce(), ciphertext, self.hash)
        except InvalidTag as exc:
            raise NoiseError("invalid Noise authentication tag") from exc
        self.authenticate(ciphertext)
        return plaintext

    def split(self) -> tuple[bytes, bytes]:
        """Return client write/read keys from the final chaining key.

        The Finish step expands the final chaining key with empty info; on
        the server the caller reverses these keys for its read/write
        directions.
        """
        return hkdf2(self.chaining_key, b"")
