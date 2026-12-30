"""Unpack decrypted WhatsApp binary frames before node decoding."""
from __future__ import annotations

import zlib


class E2EEReceiveError(Exception):
    """Base class for receive-coordinator failures."""


class ReceiveUnpackError(E2EEReceiveError):
    """The decrypted frame cannot be unpacked."""


def unpack(data: bytes) -> bytes:
    """Remove the binary compression marker and optionally decompress data.

    Markers without bit ``0x02`` set are treated as uncompressed, matching the
    reference implementation. Empty input is rejected explicitly as a local
    robustness improvement over its index/panic behavior.
    """
    if not isinstance(data, bytes):
        raise ReceiveUnpackError("decrypted frame must be bytes")
    if not data:
        raise ReceiveUnpackError("decrypted frame is empty")
    payload = data[1:]
    if data[0] & 0x02:
        try:
            return zlib.decompress(payload)
        except zlib.error as exc:
            raise ReceiveUnpackError("malformed compressed frame") from exc
    return payload


__all__ = ["ReceiveUnpackError", "unpack"]
