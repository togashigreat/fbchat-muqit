"""AES-256-CBC message encryption with PKCS#7 padding.

Behaviour of the Signal message-body cipher:

- ``encrypt`` *always* pads, appending a full block of padding when the
  plaintext is already block-aligned;
- ``decrypt`` reproduces the reference's deliberately lax unpad: it only rejects a
  pad length larger than the ciphertext length and does **not** validate the
  padding bytes.  (The separate strict PKCS#7 unpad is not used on the session
  path.)  This must match exactly or legitimately padded ciphertexts from other
  clients would fail to decrypt.
"""

from __future__ import annotations

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

BLOCK_SIZE = 16
KEY_SIZE = 32


def _check_key(key: bytes) -> None:
    if len(key) != KEY_SIZE:
        raise ValueError(f"AES-256 key must be {KEY_SIZE} bytes, got {len(key)}")


def encrypt(key: bytes, iv: bytes, plaintext: bytes) -> bytes:
    """Encrypt with PKCS#7 padding (cipher.EncryptCbc, fixed IV)."""
    _check_key(key)
    if len(iv) != BLOCK_SIZE:
        raise ValueError(f"IV must be {BLOCK_SIZE} bytes, got {len(iv)}")
    padding = BLOCK_SIZE - len(plaintext) % BLOCK_SIZE
    padded = plaintext + bytes([padding]) * padding
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc.update(padded) + enc.finalize()


def decrypt(key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
    """Decrypt and strip padding (cipher.DecryptCbc, lax unpad)."""
    _check_key(key)
    if len(iv) != BLOCK_SIZE:
        raise ValueError(f"IV must be {BLOCK_SIZE} bytes, got {len(iv)}")
    if len(ciphertext) < BLOCK_SIZE:
        raise ValueError(
            f"ciphertext is shorter than block size: {len(ciphertext)} / {BLOCK_SIZE}"
        )
    if len(ciphertext) % BLOCK_SIZE != 0:
        raise ValueError("ciphertext is not a multiple of the block size")
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = dec.update(ciphertext) + dec.finalize()
    pad_len = padded[-1]
    if pad_len > len(padded):
        raise ValueError(f"padding is greater than the length: {pad_len} / {len(padded)}")
    return padded[:-pad_len] if pad_len else padded


__all__ = ["BLOCK_SIZE", "KEY_SIZE", "decrypt", "encrypt"]
