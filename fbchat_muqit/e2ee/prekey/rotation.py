"""Signed-prekey rotation and prekey-generation retention.

Schedules are taken from the Messenger client's task definitions
(``MAWTaskDefinitions``), which are explicit:

===========  ==========================================================
``rotateKey``           every **27 days** (``g = 27 * DAY_SECONDS``)
``deleteExpiredKeys``   every **7 days** (``h = 7 * DAY_SECONDS``)
``generatePrekeys``     on start only, then event-driven
===========  ==========================================================

``MAWPreKeysCleaner`` additionally defines the retention rule for one-time
prekey *generations*: a generation older than **60 days**
(``EXPIRATION_SECONDS``) is deleted, but the two most recent generations are
always kept.

Rotation here is local state plus the published bundle: the signed prekey is
part of every prekey upload (the ``<skey>`` child), so rotating means writing a
new signed prekey and then publishing.  Old signed prekeys are **retained** so
messages still in flight against the previous one can be decrypted — that is
why the store keeps one row per id rather than replacing in place.

**Internal — do not call directly from application code.** These operations are
sequenced and scheduled by :class:`fbchat_muqit.e2ee.device_lifecycle.DeviceLifecycle`,
which owns the ordering (rotate before publish, publish before notify) and the
retry/failure policy. Calling them out of order is how a device ends up with no
prekeys or a signed prekey nobody was told about.
"""
from __future__ import annotations

import time
from dataclasses import replace

from ..signal import keys
from ..store.keystore import KeyStore
from ..store.records import DeviceRecord, SignedPreKey

#: ``MAWTaskDefinitions``: the ``rotateKey`` task re-runs every 27 days.
SIGNED_PREKEY_ROTATION_SECONDS = 27 * 24 * 60 * 60

#: ``MAWPreKeysCleaner.EXPIRATION_SECONDS``.
PREKEY_GENERATION_EXPIRY_SECONDS = 60 * 24 * 60 * 60

#: ``MAWPreKeysCleaner`` always keeps the two most recent generations.
PREKEY_GENERATION_RETENTION = 2


def needs_signed_prekey_rotation(
    device: DeviceRecord, *, now: int | None = None
) -> bool:
    """True when the device's signed prekey is due for rotation.

    ``now`` defaults to the current unix time.  A device whose timestamp is in
    the future (clock skew) is not rotated.
    """
    current = int(time.time()) if now is None else int(now)
    age = current - int(device.signed_prekey_created_at)
    return age >= SIGNED_PREKEY_ROTATION_SECONDS


def next_signed_prekey_id(device: DeviceRecord) -> int:
    """The next signed-prekey id: monotonic, never reusing the current one."""
    return int(device.signed_prekey_id) + 1


async def rotate_signed_prekey(
    store: KeyStore,
    *,
    now: int | None = None,
    rng=None,
) -> DeviceRecord:
    """Generate, persist and activate a new signed prekey.

    Returns the updated :class:`DeviceRecord`.  The previous signed prekey is
    left in the store so in-flight messages still decrypt; the device row now
    points at the new one, which is what the next prekey upload publishes.

    Nothing is sent over the network here.  Publishing the new key is
    :func:`fbchat_muqit.e2ee.prekey.publication.publish_prekeys`, which reads
    the device's current signed prekey.
    """
    device = await store.load_device()
    if device is None:
        raise ValueError("no local E2EE device to rotate")

    timestamp = int(time.time()) if now is None else int(now)
    identity = device.identity_key_pair()
    new_id = next_signed_prekey_id(device)
    record = (
        keys.generate_signed_pre_key(identity, new_id, timestamp)
        if rng is None
        else keys.generate_signed_pre_key(identity, new_id, timestamp, rng)
    )

    # Keep the historical row, then point the device at the new key.
    await store.put_signed_prekey(SignedPreKey(
        signed_prekey_id=record.id(),
        private_key=record.key_pair().private_key,
        public_key=record.key_pair().serialized_public(),
        signature=record.signature(),
        created_at=record.timestamp(),
    ))
    updated = replace(
        device,
        signed_prekey_id=record.id(),
        signed_prekey_private_key=record.key_pair().private_key,
        signed_prekey_public_key=record.key_pair().serialized_public(),
        signed_prekey_signature=record.signature(),
        signed_prekey_created_at=record.timestamp(),
    )
    await store.save_device(updated)
    return updated


async def ensure_signed_prekey(
    store: KeyStore, *, now: int | None = None, rng=None
) -> DeviceRecord | None:
    """Rotate the signed prekey when it is due; otherwise leave it alone.

    Returns the device record, or ``None`` when there is no local device.
    """
    device = await store.load_device()
    if device is None:
        return None
    if not needs_signed_prekey_rotation(device, now=now):
        return device
    return await rotate_signed_prekey(store, now=now, rng=rng)


__all__ = [
    "PREKEY_GENERATION_EXPIRY_SECONDS",
    "PREKEY_GENERATION_RETENTION",
    "SIGNED_PREKEY_ROTATION_SECONDS",
    "ensure_signed_prekey",
    "needs_signed_prekey_rotation",
    "next_signed_prekey_id",
    "rotate_signed_prekey",
]
