"""Network publication of one-time prekeys.

The Messenger web client publishes prekeys on start, on an ``encrypt``
notification whose type is ``count``, and after a prekey-digest mismatch
(``WAGenerateAndUploadPreKeysProtocol`` in the client bundle).  Until this
module existed, ``fbchat-muqit`` never published any, so every device
advertised ``otpk=no`` for its whole life.

This module is the network half only.  Local key state is owned by
:class:`~fbchat_muqit.e2ee.prekey.lifecycle.PreKeyManager`; here we reserve a
batch, build the ``encrypt/set`` stanza, send it through a caller-supplied
request seam, and record acceptance only after the server accepts it.

Failure policy mirrors the reference: a rejected upload releases the
reservation and leaves the keys available, so the next attempt retries them.
Nothing is marked uploaded before the server confirms it.

**Internal — do not call directly from application code.** These operations are
sequenced and scheduled by :class:`fbchat_muqit.e2ee.device_lifecycle.DeviceLifecycle`,
which owns the ordering (rotate before publish, publish before notify) and the
retry/failure policy. Calling them out of order is how a device ends up with no
prekeys or a signed prekey nobody was told about.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..store.keystore import KeyStore
from ..transport.node import Node
from .lifecycle import (
    REFERENCE_BATCH_SIZE,
    REFERENCE_MIN_PREKEY_COUNT,
    PreKeyManager,
    Reservation,
)
from .protocol import (
    build_prekey_count_request,
    build_prekey_upload_request,
    parse_prekey_count,
    validate_prekey_upload_response,
)

#: Reference initial batch when neither the local nor the server holds any
#: uploaded keys.  WhatsApp starts a device with 812.
INITIAL_BATCH_SIZE = 812
#: Reference routine batch size.
ROUTINE_BATCH_SIZE = REFERENCE_BATCH_SIZE
#: Reference replenishment threshold.
LOW_WATER_MARK = REFERENCE_MIN_PREKEY_COUNT

RequestSeam = "Callable[[Node], Awaitable[Node]]"


@dataclass(frozen=True, slots=True)
class PreKeySyncResult:
    """Outcome of one count-then-publish cycle."""

    server_count_before: int
    published: int
    server_count_after: int | None

    @property
    def replenished(self) -> bool:
        return self.published > 0


async def server_prekey_count(request) -> int:
    """Ask the server how many one-time prekeys it holds for this device."""
    response = await request(build_prekey_count_request(iq_id="prekey-count"))
    return parse_prekey_count(response)


async def publish_prekeys(
    request,
    store: KeyStore,
    manager: PreKeyManager,
    *,
    count: int = ROUTINE_BATCH_SIZE,
) -> int:
    """Reserve, upload and confirm ``count`` one-time prekeys.

    Returns the number of keys the server accepted.  A rejected or malformed
    response releases the reservation and re-raises, leaving the keys available
    for a later attempt.

    **Live-verified semantics (2026-11-26):** the upload *replaces* the server's
    one-time prekey set for this device rather than appending to it.  Uploading
    40 keys against a server count of 82 left the server holding 40, not 122.
    A small batch therefore *reduces* availability.  Prefer
    :func:`sync_prekeys`, which only publishes when the server is nearly empty;
    a caller invoking this directly must publish a batch at least as large as
    the pool it intends to maintain.
    """
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise ValueError("count must be a positive integer")

    device = await store.load_device()
    if device is None:
        raise ValueError("no local E2EE device to publish prekeys for")
    signed = await store.get_signed_prekey(device.signed_prekey_id)
    if signed is None:
        raise ValueError("device has no signed prekey to publish alongside")

    await manager.ensure_pool(count)
    reservation: Reservation = await manager.select_for_upload(count)
    if not reservation.ids:
        return 0

    records = []
    for prekey_id in reservation.ids:
        record = await store.get_prekey(prekey_id)
        if record is not None:
            records.append(record)
    if not records:
        await reservation.release()
        return 0

    async with reservation:
        stanza = build_prekey_upload_request(
            iq_id="prekey-upload",
            registration_id=device.registration_id,
            identity_public_key=device.identity_public_key,
            prekeys=records,
            signed_prekey=signed,
        )
        response = await request(stanza)
        validate_prekey_upload_response(response)
        accepted = await reservation.mark_uploaded()
    return accepted


async def sync_prekeys(
    request,
    store: KeyStore,
    manager: PreKeyManager,
    *,
    batch_size: int = ROUTINE_BATCH_SIZE,
    low_water_mark: int = LOW_WATER_MARK,
    force: bool = False,
) -> PreKeySyncResult:
    """Query the server count and publish a batch when it is low.

    The reference decides the batch from the counts: 812 when neither side has
    any uploaded keys, otherwise the routine batch.  Publication is skipped
    when the server already holds at least :data:`LOW_WATER_MARK` keys.

    ``force=True`` publishes even when the pool is healthy.  This is required
    after a signed-prekey rotation: the signed prekey travels in the upload, so
    skipping the upload would leave the server serving the old one while the
    local store has already moved on.
    """
    if isinstance(low_water_mark, bool) or not isinstance(low_water_mark, int) or low_water_mark < 0:
        raise ValueError("low_water_mark must be a non-negative integer")
    before = await server_prekey_count(request)
    if before >= low_water_mark and not force:
        return PreKeySyncResult(before, 0, before)

    uploaded_locally = await manager.uploaded_count()
    target = INITIAL_BATCH_SIZE if before == 0 and uploaded_locally == 0 else batch_size
    # A forced publish must not shrink a healthy pool: send at least what the
    # server already holds (the upload replaces the set).
    if force and before > target:
        target = before
    published = await publish_prekeys(request, store, manager, count=target)
    after = await server_prekey_count(request) if published else before
    return PreKeySyncResult(before, published, after)


__all__ = [
    "INITIAL_BATCH_SIZE",
    "LOW_WATER_MARK",
    "PreKeySyncResult",
    "ROUTINE_BATCH_SIZE",
    "publish_prekeys",
    "server_prekey_count",
    "sync_prekeys",
]
