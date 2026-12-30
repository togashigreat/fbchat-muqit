"""HKDF-SHA256 key derivation (Signal Protocol ``kdf``).

The whole protocol runs through three exact ``info`` strings; they live here so
no caller ever guesses a constant.  A ``None`` salt means HashLen (32) zero
bytes, per RFC 5869.
"""

from __future__ import annotations

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

INFO_WHISPER_TEXT = b"WhisperText"
INFO_WHISPER_RATCHET = b"WhisperRatchet"
INFO_WHISPER_MESSAGE_KEYS = b"WhisperMessageKeys"

# Output sizes used by the protocol.
DERIVED_SECRETS_SIZE = 64  # root key || chain key
MESSAGE_KEYS_SIZE = 80  # cipher key || mac key || iv


def derive_secrets(
    input_key_material: bytes,
    salt: bytes | None,
    info: bytes,
    output_length: int,
) -> bytes:
    """HKDF-SHA256 expand+extract (kdf.DeriveSecrets)."""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=output_length,
        salt=salt,
        info=info,
    ).derive(input_key_material)


__all__ = [
    "DERIVED_SECRETS_SIZE",
    "INFO_WHISPER_MESSAGE_KEYS",
    "INFO_WHISPER_RATCHET",
    "INFO_WHISPER_TEXT",
    "MESSAGE_KEYS_SIZE",
    "derive_secrets",
]
