"""Storage-layer records for the E2EE KeyStore.

These are the persistence boundary types: plain value objects carrying raw
bytes/ints/dicts that serialize losslessly through ``to_structure`` /
``from_structure``.  The Signal implementation never sees them; the store
layer knows how to materialize Signal objects from them (store → signal is
the only allowed dependency direction between the two layers).

All key-material fields are excluded from ``repr`` so no secret can leak
through logs or test failure output.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from ..signal import curve
from ..signal.errors import SignalError
from ..signal.keys import IdentityKeyPair, SignedPreKeyRecord

_IDENTITY_PRIV_SIZE = curve.KEY_SIZE
_IDENTITY_PUB_SIZE = curve.KEY_SIZE + 1  # 0x05-prefixed
_SIGNATURE_SIZE = curve.SIGNATURE_SIZE

#: One-time prekey IDs are carried as three bytes on the wire, so the largest
#: representable value is 0xFFFFFF.  The reference schema enforces the same
#: bound (``key_id < 16777216``).
MAX_PREKEY_ID = 0xFFFFFF


def _hex(data: bytes | None) -> str | None:
    return None if data is None else data.hex()


def _unhex(data: str | None) -> bytes | None:
    return None if data is None else bytes.fromhex(data)


@dataclass(slots=True)
class DeviceRecord:
    """The local E2EE device identity — everything needed to reconnect later
    as the SAME Signal device after a process restart.

    ``metadata`` holds opaque device identifiers (e.g. a Facebook UUID) as
    plain strings; the KeyStore never interprets them.
    """

    registration_id: int
    identity_private_key: bytes = field(repr=False)
    identity_public_key: bytes
    signed_prekey_id: int
    signed_prekey_private_key: bytes = field(repr=False)
    signed_prekey_public_key: bytes
    signed_prekey_signature: bytes = field(repr=False)
    signed_prekey_created_at: int
    next_prekey_id: int
    device_id: int = 1
    metadata: dict[str, str] = field(default_factory=dict, repr=False)
    # Legacy schema-v1 rows have no Noise material.  ``None`` is therefore
    # accepted on load, but stores reject incomplete material on save.
    noise_private_key: bytes | None = field(default=None, repr=False)
    noise_public_key: bytes | None = None

    def __post_init__(self) -> None:
        if len(self.identity_private_key) != _IDENTITY_PRIV_SIZE:
            raise SignalError("identity private key must be 32 bytes")
        if len(self.identity_public_key) != _IDENTITY_PUB_SIZE:
            raise SignalError("identity public key must be 33 bytes (0x05-prefixed)")
        if len(self.signed_prekey_private_key) != _IDENTITY_PRIV_SIZE:
            raise SignalError("signed prekey private key must be 32 bytes")
        if len(self.signed_prekey_public_key) != _IDENTITY_PUB_SIZE:
            raise SignalError("signed prekey public key must be 33 bytes")
        if len(self.signed_prekey_signature) != _SIGNATURE_SIZE:
            raise SignalError("signed prekey signature must be 64 bytes")
        if self.noise_private_key is not None and len(self.noise_private_key) != _IDENTITY_PRIV_SIZE:
            raise SignalError("noise private key must be 32 bytes")
        if self.noise_public_key is not None and len(self.noise_public_key) != _IDENTITY_PRIV_SIZE:
            raise SignalError("noise public key must be 32 bytes")
        if (self.noise_private_key is None) != (self.noise_public_key is None):
            raise SignalError("noise private and public keys must be provided together")

    def require_noise(self) -> tuple[bytes, bytes]:
        """Return complete Noise material, rejecting legacy incomplete rows."""
        if self.noise_private_key is None or self.noise_public_key is None:
            raise SignalError("device has no complete Noise keypair")
        return self.noise_private_key, self.noise_public_key

    # -- signal objects (store → signal direction only) -----------------------

    def identity_key_pair(self) -> IdentityKeyPair:
        """Materialize the Signal identity key pair."""
        return IdentityKeyPair.from_key_pair(
            curve.KeyPair(self.identity_private_key, curve.parse_public(self.identity_public_key))
        )

    def signed_prekey_record(self) -> SignedPreKeyRecord:
        """Materialize the Signal signed prekey record."""
        key_pair = curve.KeyPair(
            self.signed_prekey_private_key, curve.parse_public(self.signed_prekey_public_key)
        )
        return SignedPreKeyRecord(
            self.signed_prekey_id, self.signed_prekey_created_at, key_pair,
            self.signed_prekey_signature,
        )

    # -- serialization ---------------------------------------------------------

    def to_structure(self) -> dict[str, Any]:
        return {
            "registration_id": self.registration_id,
            "identity_private_key_hex": _hex(self.identity_private_key),
            "identity_public_key_hex": _hex(self.identity_public_key),
            "signed_prekey_id": self.signed_prekey_id,
            "signed_prekey_private_key_hex": _hex(self.signed_prekey_private_key),
            "signed_prekey_public_key_hex": _hex(self.signed_prekey_public_key),
            "signed_prekey_signature_hex": _hex(self.signed_prekey_signature),
            "signed_prekey_created_at": self.signed_prekey_created_at,
            "next_prekey_id": self.next_prekey_id,
            "noise_private_key_hex": _hex(self.noise_private_key),
            "noise_public_key_hex": _hex(self.noise_public_key),
            "device_id": self.device_id,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_structure(cls, structure: Mapping[str, Any]) -> "DeviceRecord":
        return cls(
            registration_id=structure["registration_id"],
            identity_private_key=_unhex(structure["identity_private_key_hex"]),
            identity_public_key=_unhex(structure["identity_public_key_hex"]),
            signed_prekey_id=structure["signed_prekey_id"],
            signed_prekey_private_key=_unhex(structure["signed_prekey_private_key_hex"]),
            signed_prekey_public_key=_unhex(structure["signed_prekey_public_key_hex"]),
            signed_prekey_signature=_unhex(structure["signed_prekey_signature_hex"]),
            signed_prekey_created_at=structure["signed_prekey_created_at"],
            next_prekey_id=structure["next_prekey_id"],
            noise_private_key=_unhex(structure.get("noise_private_key_hex")),
            noise_public_key=_unhex(structure.get("noise_public_key_hex")),
            device_id=structure.get("device_id", 1),
            metadata=dict(structure.get("metadata", {})),
        )


@dataclass(slots=True)
class OneTimePreKey:
    """A stored one-time prekey (private key kept locally until an incoming
    PreKeySignalMessage consumes it).

    ``uploaded`` means the server has *accepted* the key; ``reserved`` means a
    local operation has claimed it and no other consumer may select it.  They
    are deliberately separate: a reservation never implies server acceptance.
    """

    prekey_id: int
    private_key: bytes = field(repr=False)
    public_key: bytes
    uploaded: bool = False
    reserved: bool = False

    def __post_init__(self) -> None:
        if len(self.private_key) != _IDENTITY_PRIV_SIZE:
            raise SignalError("prekey private key must be 32 bytes")
        if len(self.public_key) != _IDENTITY_PUB_SIZE:
            raise SignalError("prekey public key must be 33 bytes (0x05-prefixed)")
        # Allocation starts at 1: id 0 is indistinguishable from "absent" in
        # the Signal prekey message.
        if not 1 <= self.prekey_id <= MAX_PREKEY_ID:
            raise SignalError(
                f"prekey id must be in 1..{MAX_PREKEY_ID}, got {self.prekey_id}"
            )
        # A key the server has accepted can never also be locally reserved.
        if self.uploaded and self.reserved:
            raise SignalError("a prekey cannot be both uploaded and reserved")

    def key_pair(self) -> curve.KeyPair:
        return curve.KeyPair(self.private_key, curve.parse_public(self.public_key))

    def to_structure(self) -> dict[str, Any]:
        return {
            "prekey_id": self.prekey_id,
            "private_key_hex": _hex(self.private_key),
            "public_key_hex": _hex(self.public_key),
            "uploaded": self.uploaded,
            "reserved": self.reserved,
        }

    @classmethod
    def from_structure(cls, structure: Mapping[str, Any]) -> "OneTimePreKey":
        return cls(
            prekey_id=structure["prekey_id"],
            private_key=_unhex(structure["private_key_hex"]),
            public_key=_unhex(structure["public_key_hex"]),
            uploaded=structure.get("uploaded", False),
            reserved=structure.get("reserved", False),
        )


@dataclass(slots=True)
class SignedPreKey:
    """A stored signed prekey."""

    signed_prekey_id: int
    private_key: bytes = field(repr=False)
    public_key: bytes
    signature: bytes = field(repr=False)
    created_at: int = 0

    def __post_init__(self) -> None:
        if len(self.private_key) != _IDENTITY_PRIV_SIZE:
            raise SignalError("signed prekey private key must be 32 bytes")
        if len(self.public_key) != _IDENTITY_PUB_SIZE:
            raise SignalError("signed prekey public key must be 33 bytes")
        if len(self.signature) != _SIGNATURE_SIZE:
            raise SignalError("signed prekey signature must be 64 bytes")

    def to_structure(self) -> dict[str, Any]:
        return {
            "signed_prekey_id": self.signed_prekey_id,
            "private_key_hex": _hex(self.private_key),
            "public_key_hex": _hex(self.public_key),
            "signature_hex": _hex(self.signature),
            "created_at": self.created_at,
        }

    @classmethod
    def from_structure(cls, structure: Mapping[str, Any]) -> "SignedPreKey":
        return cls(
            signed_prekey_id=structure["signed_prekey_id"],
            private_key=_unhex(structure["private_key_hex"]),
            public_key=_unhex(structure["public_key_hex"]),
            signature=_unhex(structure["signature_hex"]),
            created_at=structure.get("created_at", 0),
        )


@dataclass(slots=True)
class StoredIdentity:
    """A trusted remote identity key."""

    address: str
    identity_key: bytes  # serialized 33 bytes
    first_seen: int
    last_seen: int

    def to_structure(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "identity_key_hex": _hex(self.identity_key),
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
        }

    @classmethod
    def from_structure(cls, structure: Mapping[str, Any]) -> "StoredIdentity":
        return cls(
            address=structure["address"],
            identity_key=_unhex(structure["identity_key_hex"]),
            first_seen=structure["first_seen"],
            last_seen=structure["last_seen"],
        )


class IdentitySaveStatus(Enum):
    """Outcome of saving a remote identity key.

    CHANGED means the observed key differs from the stored one and the stored
    key was NOT overwritten — carry both keys to the future
    IdentityChangedError/event mechanism.
    """

    CREATED = "created"
    UNCHANGED = "unchanged"
    CHANGED = "changed"
    REJECTED = "rejected"  # trust_first_use=False and no identity stored yet


@dataclass(slots=True)
class IdentitySaveResult:
    status: IdentitySaveStatus
    stored_key: bytes | None  # the key that REMAINS stored (None if rejected)
    incoming_key: bytes


@dataclass(slots=True)
class DeviceInfo:
    """One cached recipient device (opaque metadata; refreshed out of band)."""

    owner: str
    device_id: int
    info: dict[str, str]
    refreshed_at: int

    def to_structure(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "device_id": self.device_id,
            "info": dict(self.info),
            "refreshed_at": self.refreshed_at,
        }

    @classmethod
    def from_structure(cls, structure: Mapping[str, Any]) -> "DeviceInfo":
        return cls(
            owner=structure["owner"],
            device_id=structure["device_id"],
            info=dict(structure["info"]),
            refreshed_at=structure["refreshed_at"],
        )


def now() -> int:
    """Epoch seconds used for all store timestamps."""
    return int(time.time())


__all__ = [
    "DeviceRecord",
    "DeviceInfo",
    "IdentitySaveResult",
    "IdentitySaveStatus",
    "MAX_PREKEY_ID",
    "OneTimePreKey",
    "SignedPreKey",
    "StoredIdentity",
    "now",
]
