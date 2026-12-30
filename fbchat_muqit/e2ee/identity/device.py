"""Offline local-device identity and registration material.

This module creates the durable cryptographic material needed by the later
registration phase.  It deliberately has no HTTP, cookie, CAT, or transport
code.  Noise keys are represented as raw Curve25519 values; Signal identity
and signed-prekey public values in :class:`DeviceRecord` retain their
0x05-prefixed serialization.
"""

from __future__ import annotations

import uuid as uuidlib
from dataclasses import dataclass, field
from typing import Callable

from ..signal import curve, keys
from ..store.records import DeviceRecord

MAX_REGISTRATION_ID = 16_380
FACEBOOK_UUID_METADATA_KEY = "facebook_uuid"
DEVICE_UUID_METADATA_KEY = "device_uuid"
UUIDFactory = Callable[[], uuidlib.UUID | str]


def generate_registration_id(
    rng: curve.RandomProvider = curve.default_rng,
) -> int:
    """Generate the Signal registration ID in ``1..16380``.

    The rejection step samples uniformly instead of reducing modulo
    ``MAX_REGISTRATION_ID``, so there is no modulo bias, while still allowing
    deterministic fixtures.
    """
    span = 1 << 32
    limit = span - (span % MAX_REGISTRATION_ID)
    while True:
        value = int.from_bytes(rng(4), "big")
        if value < limit:
            return value % MAX_REGISTRATION_ID + 1


def _uuid_text(uuid_factory: UUIDFactory | None) -> str:
    value = uuidlib.uuid4() if uuid_factory is None else uuid_factory()
    if isinstance(value, uuidlib.UUID):
        return str(value)
    parsed = uuidlib.UUID(str(value))
    return str(parsed)


@dataclass(slots=True)
class DeviceIdentity:
    """Generated local device material before it is handed to a store."""

    record: DeviceRecord
    identity_key_pair: keys.IdentityKeyPair = field(repr=False)
    signed_prekey: keys.SignedPreKeyRecord = field(repr=False)
    noise_key_pair: curve.KeyPair = field(repr=False)
    device_uuid: str

    @property
    def facebook_uuid(self) -> str:
        return self.device_uuid


def generate_device(
    *,
    rng: curve.RandomProvider = curve.default_rng,
    timestamp: int = 0,
    signed_prekey_id: int = 1,
    device_id: int = 1,
    uuid_factory: UUIDFactory | None = None,
    metadata: dict[str, str] | None = None,
) -> DeviceIdentity:
    """Generate a complete synthetic-or-production-ready local device.

    Defaults use OS randomness and a fresh UUID.  Tests should inject both
    ``rng`` and ``uuid_factory``.  No generated value is transmitted here.
    """
    registration_id = generate_registration_id(rng)
    identity_key_pair = keys.IdentityKeyPair.generate(rng)
    signed_prekey = keys.generate_signed_pre_key(
        identity_key_pair, signed_prekey_id, timestamp, rng
    )
    noise_key_pair = curve.KeyPair.generate(rng)
    device_uuid = _uuid_text(uuid_factory)

    device_metadata = dict(metadata or {})
    device_metadata.setdefault(FACEBOOK_UUID_METADATA_KEY, device_uuid)
    device_metadata.setdefault(DEVICE_UUID_METADATA_KEY, device_uuid)
    record = DeviceRecord(
        registration_id=registration_id,
        identity_private_key=identity_key_pair.private_key,
        identity_public_key=identity_key_pair.public_key.serialize(),
        signed_prekey_id=signed_prekey.id(),
        signed_prekey_private_key=signed_prekey.key_pair().private_key,
        signed_prekey_public_key=signed_prekey.key_pair().serialized_public(),
        signed_prekey_signature=signed_prekey.signature(),
        signed_prekey_created_at=signed_prekey.timestamp(),
        next_prekey_id=1,
        device_id=device_id,
        metadata=device_metadata,
        noise_private_key=noise_key_pair.private_key,
        noise_public_key=noise_key_pair.public_key,
    )
    return DeviceIdentity(record, identity_key_pair, signed_prekey, noise_key_pair, device_uuid)


create_device = generate_device

__all__ = [
    "DEVICE_UUID_METADATA_KEY",
    "DeviceIdentity",
    "FACEBOOK_UUID_METADATA_KEY",
    "MAX_REGISTRATION_ID",
    "create_device",
    "generate_device",
    "generate_registration_id",
]
