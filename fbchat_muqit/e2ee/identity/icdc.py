"""Offline ICDC identity-list construction and verification.

The bytes produced here are the exact proto2 payload signed by the reference
registration flow.  This module only handles fixtures and serialization; it
never fetches identities or sends a registration request.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

from google.protobuf.message import DecodeError

from ..signal import curve
from .proto import ICDCIdentityList, SignedICDCIdentityList

_IDENTITY_SIZE = curve.KEY_SIZE
_RAW_URLSAFE = re.compile(r"^[A-Za-z0-9_-]*$")
_INT32_MAX = 2**31 - 1
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


class ICDCError(ValueError):
    """Malformed or internally inconsistent ICDC data."""


def decode_raw_urlsafe(value: str, *, field: str = "identity") -> bytes:
    """Decode raw URL-safe Base64 strictly (no ``=`` padding)."""
    if not isinstance(value, str) or not _RAW_URLSAFE.fullmatch(value):
        raise ICDCError(f"{field} is not raw URL-safe Base64")
    if len(value) % 4 == 1:
        raise ICDCError(f"{field} has invalid Base64 length")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, binascii.Error) as exc:
        raise ICDCError(f"invalid {field} Base64") from exc
    # Raw URL-safe Base64 rejects non-canonical trailing bits.  Python's
    # decoder is more permissive, so round-trip to enforce the same wire form.
    canonical = base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii")
    if canonical != value:
        raise ICDCError(f"{field} is not canonical raw URL-safe Base64")
    return decoded


def parse_device_identities(values: Iterable[str]) -> list[bytes]:
    """Decode and validate fetched identities while preserving their order."""
    result = []
    for index, value in enumerate(values):
        identity = decode_raw_urlsafe(value, field=f"device_identities[{index}]")
        if len(identity) != _IDENTITY_SIZE:
            raise ICDCError(
                f"device_identities[{index}] must decode to {_IDENTITY_SIZE} bytes"
            )
        result.append(identity)
    return result


def calculate_ihash(identities: Iterable[bytes]) -> bytes:
    """Return the first ten SHA-256 bytes over sorted raw identity values."""
    checked = [_validate_raw_identity(value, f"identities[{i}]") for i, value in enumerate(identities)]
    return hashlib.sha256(b"".join(sorted(checked))).digest()[:10]


def _validate_raw_identity(value: bytes, field: str) -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise ICDCError(f"{field} must be bytes")
    value = bytes(value)
    if len(value) != _IDENTITY_SIZE:
        raise ICDCError(f"{field} must be {_IDENTITY_SIZE} bytes")
    return value


def _validate_sequence(value: int) -> int:
    if type(value) is not int or not 0 <= value <= _INT32_MAX:
        raise ICDCError("ICDC sequence must be an int32")
    return value


def _validate_timestamp(value: int) -> int:
    if type(value) is not int or not _INT64_MIN <= value <= _INT64_MAX:
        raise ICDCError("ICDC timestamp must be an int64")
    return value


@dataclass(frozen=True, slots=True)
class ICDCBundle:
    """Unsigned details, signature, and signed wrapper bytes."""

    identities: tuple[bytes, ...]
    sequence: int
    timestamp: int
    signing_device_index: int
    details: bytes
    signature: bytes
    serialized: bytes


@dataclass(frozen=True, slots=True)
class ParsedICDCBundle:
    """Validated contents of a serialized signed ICDC wrapper."""

    identities: tuple[bytes, ...]
    sequence: int
    timestamp: int
    signing_device_index: int
    details: bytes
    signature: bytes


def build_icdc_bundle(
    fetched_identities: Sequence[bytes],
    local_identity: bytes,
    *,
    icdc_seq: int,
    timestamp: int,
    identity_private_key: bytes,
    signature_nonce: bytes | None = None,
) -> ICDCBundle:
    """Build and sign the exact ICDC protobuf wrapper.

    ``fetched_identities`` is copied, never sorted or mutated.  The local
    identity is appended and the sequence incremented only when absent.
    """
    identities = [
        _validate_raw_identity(identity, f"fetched_identities[{index}]")
        for index, identity in enumerate(fetched_identities)
    ]
    local_identity = _validate_raw_identity(local_identity, "local_identity")
    sequence = _validate_sequence(icdc_seq)
    timestamp = _validate_timestamp(timestamp)
    try:
        signing_index = identities.index(local_identity)
    except ValueError:
        signing_index = len(identities)
        identities.append(local_identity)
        sequence += 1
        if sequence > _INT32_MAX:
            raise ICDCError("ICDC sequence overflow")

    unsigned = ICDCIdentityList(
        seq=sequence,
        timestamp=timestamp,
        devices=identities,
        signingDeviceIndex=signing_index,
    )
    details = unsigned.SerializeToString(deterministic=True)
    signature = curve.sign(identity_private_key, details, nonce=signature_nonce)
    if len(signature) != curve.SIGNATURE_SIZE:  # defensive boundary check
        raise ICDCError("ICDC signature must be 64 bytes")
    wrapper = SignedICDCIdentityList(details=details, signature=signature)
    serialized = wrapper.SerializeToString(deterministic=True)
    return ICDCBundle(
        tuple(identities), sequence, timestamp, signing_index,
        details, signature, serialized,
    )


def build_icdc_from_encoded(
    fetched_identities: Iterable[str],
    local_identity: bytes,
    **kwargs,
) -> ICDCBundle:
    """Decode fetched raw URL-safe identities, then build an ICDC bundle."""
    return build_icdc_bundle(parse_device_identities(fetched_identities), local_identity, **kwargs)


def parse_signed_icdc(
    serialized: bytes,
    *,
    verify_public_key: bytes | None = None,
) -> ParsedICDCBundle:
    """Parse, validate, and optionally verify a signed ICDC wrapper."""
    wrapper = SignedICDCIdentityList()
    try:
        wrapper.ParseFromString(bytes(serialized))
    except (DecodeError, TypeError, ValueError) as exc:
        raise ICDCError("malformed SignedICDCIdentityList") from exc
    if not wrapper.HasField("details") or not wrapper.HasField("signature"):
        raise ICDCError("signed ICDC wrapper requires details and signature")
    details = bytes(wrapper.details)
    signature = bytes(wrapper.signature)
    if len(signature) != curve.SIGNATURE_SIZE:
        raise ICDCError("ICDC signature must be 64 bytes")

    unsigned = ICDCIdentityList()
    try:
        unsigned.ParseFromString(details)
    except (DecodeError, TypeError, ValueError) as exc:
        raise ICDCError("malformed ICDC details") from exc
    required = ("seq", "timestamp", "signingDeviceIndex")
    if any(not unsigned.HasField(name) for name in required):
        raise ICDCError("ICDC details missing required fields")
    sequence = _validate_sequence(unsigned.seq)
    timestamp = _validate_timestamp(unsigned.timestamp)
    identities = tuple(
        _validate_raw_identity(bytes(identity), f"devices[{index}]")
        for index, identity in enumerate(unsigned.devices)
    )
    signing_index = unsigned.signingDeviceIndex
    if not 0 <= signing_index < len(identities):
        raise ICDCError("ICDC signing device index is out of range")
    if verify_public_key is not None:
        verify_public_key = _validate_raw_identity(verify_public_key, "verify_public_key")
        if not curve.verify(verify_public_key, details, signature):
            raise ICDCError("invalid ICDC signature")
    return ParsedICDCBundle(
        identities, sequence, timestamp, signing_index, details, signature
    )


# Short aliases used by callers that treat this as a serialization helper.
build_icdc = build_icdc_bundle
parse_icdc = parse_signed_icdc

__all__ = [
    "ICDCBundle",
    "ICDCError",
    "ParsedICDCBundle",
    "build_icdc",
    "build_icdc_bundle",
    "build_icdc_from_encoded",
    "calculate_ihash",
    "decode_raw_urlsafe",
    "parse_device_identities",
    "parse_icdc",
    "parse_signed_icdc",
]
