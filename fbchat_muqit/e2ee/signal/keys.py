"""Identity, prekey, and bundle key types.

All public keys are carried in the Signal serialized form: 33 bytes with the
leading ``DJB_TYPE`` (0x05) prefix.  Raw 32-byte points only exist inside
:class:`curve.KeyPair`.

Signed prekey signatures are made by the **identity** key over the
0x05-prefixed serialized signed-prekey public point — verified identically when
processing a prekey bundle (pinned by vector C-prekey-bundle).
"""

from __future__ import annotations

from . import curve
from .curve import KeyPair, RandomProvider
from .errors import InvalidKeyError

SIGNATURE_SIZE = curve.SIGNATURE_SIZE


class IdentityKey:
    """A Curve25519 public identity key."""

    __slots__ = ("_serialized",)

    def __init__(self, serialized_public: bytes) -> None:
        if len(serialized_public) != curve.KEY_SIZE + 1:
            raise InvalidKeyError(
                f"serialized identity key must be {curve.KEY_SIZE + 1} bytes, "
                f"got {len(serialized_public)}"
            )
        if serialized_public[0] != curve.DJB_TYPE:
            raise InvalidKeyError(f"bad identity key type 0x{serialized_public[0]:02x}")
        self._serialized = serialized_public

    @classmethod
    def from_key_pair(cls, key_pair: KeyPair) -> "IdentityKey":
        return cls(key_pair.serialized_public())

    def serialize(self) -> bytes:
        """0x05-prefixed 33-byte form."""
        return self._serialized

    def raw_public(self) -> bytes:
        return curve.parse_public(self._serialized)

    def fingerprint(self) -> str:
        return self._serialized.hex()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, IdentityKey) and self._serialized == other._serialized

    def __hash__(self) -> int:
        return hash(self._serialized)

    def __repr__(self) -> str:  # public key only
        return f"IdentityKey({self._serialized.hex()[:12]}…)"


class IdentityKeyPair:
    """Identity signing/agreement key pair."""

    __slots__ = ("public_key", "private_key")

    def __init__(self, public_key: IdentityKey, private_key: bytes) -> None:
        self.public_key = public_key
        self.private_key = private_key

    @classmethod
    def generate(cls, rng: RandomProvider = curve.default_rng) -> "IdentityKeyPair":
        return cls.from_key_pair(KeyPair.generate(rng))

    @classmethod
    def from_key_pair(cls, key_pair: KeyPair) -> "IdentityKeyPair":
        return cls(IdentityKey.from_key_pair(key_pair), key_pair.private_key)

    def __repr__(self) -> str:  # pragma: no cover - must never leak keys
        return "IdentityKeyPair(<secret>)"


def generate_signed_pre_key(
    identity_key_pair: IdentityKeyPair,
    signed_prekey_id: int,
    timestamp: int = 0,
    rng: RandomProvider = curve.default_rng,
) -> "SignedPreKeyRecord":
    """Signed prekey + XEdDSA signature.

    Entropy: one 32-byte key pair draw followed by one 64-byte nonce draw,
    matching the reference's call sequence.
    """
    key_pair = KeyPair.generate(rng)
    signature = curve.sign(identity_key_pair.private_key, key_pair.serialized_public(), rng(curve.SIGNATURE_SIZE))
    return SignedPreKeyRecord(signed_prekey_id, timestamp, key_pair, signature)


class PreKeyRecord:
    """A stored one-time prekey."""

    __slots__ = ("_id", "_key_pair")

    def __init__(self, prekey_id: int, key_pair: KeyPair) -> None:
        self._id = prekey_id
        self._key_pair = key_pair

    @classmethod
    def generate(cls, prekey_id: int, rng: RandomProvider = curve.default_rng) -> "PreKeyRecord":
        return cls(prekey_id, KeyPair.generate(rng))

    def id(self) -> int:
        return self._id

    def key_pair(self) -> KeyPair:
        return self._key_pair

    def __repr__(self) -> str:  # pragma: no cover - must never leak keys
        return f"PreKeyRecord(id={self._id})"


class SignedPreKeyRecord:
    """A stored signed prekey."""

    __slots__ = ("_id", "_timestamp", "_key_pair", "_signature")

    def __init__(
        self,
        signed_prekey_id: int,
        timestamp: int,
        key_pair: KeyPair,
        signature: bytes,
    ) -> None:
        if len(signature) != SIGNATURE_SIZE:
            raise InvalidKeyError(
                f"signature must be {SIGNATURE_SIZE} bytes, got {len(signature)}"
            )
        self._id = signed_prekey_id
        self._timestamp = timestamp
        self._key_pair = key_pair
        self._signature = signature

    def id(self) -> int:
        return self._id

    def timestamp(self) -> int:
        return self._timestamp

    def key_pair(self) -> KeyPair:
        return self._key_pair

    def signature(self) -> bytes:
        return self._signature

    def __repr__(self) -> str:  # pragma: no cover - must never leak keys
        return f"SignedPreKeyRecord(id={self._id})"


class PreKeyBundle:
    """The bundle a responder publishes."""

    __slots__ = (
        "registration_id",
        "device_id",
        "prekey_id",
        "signed_prekey_id",
        "prekey_public",
        "signed_prekey_public",
        "signed_prekey_signature",
        "identity_key",
    )

    def __init__(
        self,
        registration_id: int,
        device_id: int,
        prekey_id: int | None,
        signed_prekey_id: int,
        prekey_public: bytes | None,
        signed_prekey_public: bytes,
        signed_prekey_signature: bytes,
        identity_key: bytes,
    ) -> None:
        self.registration_id = registration_id
        self.device_id = device_id
        self.prekey_id = prekey_id
        self.signed_prekey_id = signed_prekey_id
        self.prekey_public = prekey_public  # serialized 33 bytes or None
        self.signed_prekey_public = signed_prekey_public  # serialized 33 bytes
        self.signed_prekey_signature = signed_prekey_signature
        self.identity_key = identity_key  # serialized 33 bytes


__all__ = [
    "IdentityKey",
    "IdentityKeyPair",
    "PreKeyBundle",
    "PreKeyRecord",
    "SignedPreKeyRecord",
    "generate_signed_pre_key",
]
