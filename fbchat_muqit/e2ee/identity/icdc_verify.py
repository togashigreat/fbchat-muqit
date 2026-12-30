"""Verification and sequence tracking for the ICDC device-identity list.

The ``<icdc>`` blob a directory entry carries is a *signed* list of the account's
device identity keys (``ICDCIdentityList`` inside ``SignedICDCIdentityList``).
The signature is made by one of those devices — the one at
``signingDeviceIndex`` — so the list can be checked without any extra key
material: verify against the identity key that the list itself names.

This module also tracks the sequence number, so a caller can tell that the
list moved between two observations.  Sequence ``0`` is what the Messenger
server currently returns (live-verified), so tracking is informational rather
than a hard ordering guarantee.
"""
from __future__ import annotations

from dataclasses import dataclass

from .icdc import ICDCError, ParsedICDCBundle, parse_signed_icdc


class ICDCVerificationError(ValueError):
    """The ICDC list is malformed, unsigned, or signed by an untrusted key."""


@dataclass(frozen=True, slots=True)
class VerifiedICDC:
    """A parsed ICDC list plus the identity key that signed it."""

    identities: tuple[bytes, ...]
    sequence: int
    timestamp: int
    signing_device_index: int
    signing_identity: bytes
    signature_valid: bool

    @property
    def signing_identity_key(self) -> bytes:
        """The signing device's identity in 33-byte ``0x05``-prefixed form."""
        return b"\x05" + self.signing_identity


def verify_icdc(signed: bytes) -> VerifiedICDC:
    """Parse ``signed`` and verify it against the identity it names as signer.

    Raises :class:`ICDCVerificationError` when the blob is malformed or the
    signature does not verify.  ``signing_identity`` is 32 raw bytes.
    """
    if not isinstance(signed, (bytes, bytearray)):
        raise ICDCVerificationError("signed ICDC blob must be bytes")
    blob = bytes(signed)
    try:
        parsed: ParsedICDCBundle = parse_signed_icdc(blob)
    except ICDCError as exc:
        raise ICDCVerificationError(f"malformed ICDC list: {exc}") from exc
    signing = parsed.identities[parsed.signing_device_index]
    try:
        verified = parse_signed_icdc(blob, verify_public_key=signing)
    except ICDCError as exc:
        raise ICDCVerificationError(f"ICDC signature invalid: {exc}") from exc
    return VerifiedICDC(
        identities=tuple(verified.identities),
        sequence=verified.sequence,
        timestamp=verified.timestamp,
        signing_device_index=verified.signing_device_index,
        signing_identity=signing,
        signature_valid=True,
    )


def contains_identity(verified: VerifiedICDC, identity_key: bytes) -> bool:
    """True when ``identity_key`` (32 or 33 bytes) is in the list."""
    if not isinstance(identity_key, (bytes, bytearray)):
        raise TypeError("identity_key must be bytes")
    value = bytes(identity_key)
    if len(value) == 33:
        if value[0] != 0x05:
            raise ValueError("a 33-byte identity must carry the 0x05 prefix")
        value = value[1:]
    elif len(value) != 32:
        raise ValueError("identity_key must be 32 or 33 bytes")
    return value in verified.identities


@dataclass(slots=True)
class ICDCSequenceTracker:
    """Remembers the last sequence seen per account.

    ``advanced`` reports whether an observation moved the sequence forward.
    The Messenger server currently returns ``seq=0`` (live-verified), so a
    caller must not treat "no advance" as an error.
    """

    _seen: dict[str, int] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self._seen is None:
            self._seen = {}

    def observe(self, account: str, sequence: int) -> bool:
        """Record ``sequence`` for ``account``; True when it increased."""
        if not isinstance(account, str) or not account:
            raise ValueError("account must be a non-empty string")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("sequence must be a non-negative integer")
        previous = self._seen.get(account)
        self._seen[account] = sequence
        return previous is not None and sequence > previous

    def last(self, account: str) -> int | None:
        return self._seen.get(account)


__all__ = [
    "ICDCSequenceTracker",
    "ICDCVerificationError",
    "VerifiedICDC",
    "contains_identity",
    "verify_icdc",
]
