"""Offline one-time prekey lifecycle management.

The manager owns local prekey state only.  It performs no network I/O, holds
no reference to a transport, and never marks a key as uploaded on its own:
:meth:`Reservation.mark_uploaded` exists solely so a future caller can record
server acceptance *after* a successful upload.

State model (see :class:`~fbchat_muqit.e2ee.store.records.OneTimePreKey`)::

    generated   -> transient; not persisted until insert
    available   -> uploaded=0, reserved=0
    reserved    -> uploaded=0, reserved=1   (claimed by one Reservation)
    uploaded    -> uploaded=1, reserved=0   (server accepted the batch)
    consumed    -> row deleted after a successful decrypt

A reservation is local bookkeeping.  It never implies server acceptance, and
the store refuses to move a key straight from available to uploaded.

Ownership
---------
One ``PreKeyManager`` instance owns every reservation it creates: it records
the ids it handed out and refuses to settle ids it does not own.  The intended
deployment is one manager per account per event loop (matching one ``Client``
per account), which is why no cross-process reservation token is needed.  Two
managers sharing one store would each only be able to settle their own ids, so
neither can release the other's claim by accident.

``ensure_pool`` is serialized by an ``asyncio.Lock`` owned by this manager, so
concurrent callers cannot each generate a full batch.  Like every other
asyncio primitive here, the manager is bound to the event loop it first runs
in; create one manager per loop.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Sequence

from ..signal import curve
from ..store.keystore import KeyStore
from ..store.records import MAX_PREKEY_ID, OneTimePreKey

#: Reference batch size for a routine upload.  Kept here as a documented
#: constant only; nothing schedules an upload.
REFERENCE_BATCH_SIZE = 50
#: Reference replenishment threshold.
REFERENCE_MIN_PREKEY_COUNT = 5
#: ``MAWPreKeysCleaner.EXPIRATION_SECONDS``: a generation older than this is
#: expired once newer generations exist.
PREKEY_GENERATION_EXPIRY_SECONDS = 60 * 24 * 60 * 60
#: ``MAWPreKeysCleaner`` always keeps the two most recent generations.
PREKEY_GENERATION_RETENTION = 2


def _now() -> int:
    return int(time.time())


class PreKeyLifecycleError(RuntimeError):
    """A reservation was settled by someone who does not own it."""


@dataclass(slots=True)
class Reservation:
    """The exact prekeys one planned upload claimed.

    Exactly one settlement is allowed: :meth:`mark_uploaded` after the server
    accepted the batch, or :meth:`release` when it did not.  Used as an async
    context manager, an unsettled reservation is released on exit — so an
    ordinary exception between reservation and upload cannot leak a claim.
    """

    ids: tuple[int, ...]
    _manager: "PreKeyManager" = field(repr=False)
    _settled: bool = field(default=False, repr=False)

    @property
    def settled(self) -> bool:
        return self._settled

    async def mark_uploaded(self) -> int:
        """Record server acceptance for exactly these ids."""
        if self._settled:
            raise PreKeyLifecycleError("reservation already settled")
        # Ownership is checked before any state changes, so a refused settle
        # leaves the reservation usable by its real owner.
        self._manager._require_owned(self.ids)
        self._settled = True
        return await self._manager._settle_uploaded(self.ids)

    async def release(self) -> int:
        """Drop the claim without changing uploaded state."""
        if self._settled:
            return 0
        self._manager._require_owned(self.ids)
        self._settled = True
        return await self._manager._settle_released(self.ids)

    async def __aenter__(self) -> "Reservation":
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        if not self._settled:
            await self.release()


class PreKeyManager:
    """Generate, persist, reserve, and record prekey state.  No network."""

    def __init__(self, store: KeyStore, *, rng: curve.RandomProvider = curve.default_rng) -> None:
        self._store = store
        self._rng = rng
        self._owned: set[int] = set()
        self._pool_lock = asyncio.Lock()

    async def ensure_pool(self, target: int) -> int:
        """Generate and persist prekeys until ``target`` are available.

        "Available" means unuploaded and unreserved.  Concurrent calls are
        serialized, so N concurrent ``ensure_pool(N)`` requests leave the pool
        at N rather than N*N.  Returns the number of keys generated.
        """
        if isinstance(target, bool) or not isinstance(target, int) or target < 0:
            raise ValueError("target must be a non-negative integer")
        if target == 0:
            return 0

        async with self._pool_lock:
            available = await self._store.count_prekeys(uploaded=False, reserved=False)
            missing = target - available
            if missing <= 0:
                return 0

            ids = await self._store.allocate_prekey_ids(missing)
            records = []
            for prekey_id in ids:
                pair = curve.KeyPair.generate(self._rng)
                records.append(OneTimePreKey(
                    prekey_id=prekey_id,
                    private_key=pair.private_key,
                    public_key=pair.serialized_public(),
                ))
            # Stamp the batch as one generation so retention can expire it as a
            # unit (MAWPreKeysCleaner works per generation, not per key).
            generation_id = await self._store.record_prekey_generation(_now())
            await self._store.insert_prekeys(records, generation_id=generation_id)
            return len(records)

    async def clear_expired_generations(
        self, *, now: int | None = None
    ) -> int:
        """Delete keys from expired generations; returns how many were removed.

        The client keeps the two most recent generations and expires any older
        generation after 60 days (``MAWPreKeysCleaner``).  Legacy keys with no
        generation stamp are never expired.
        """
        return await self._store.clear_expired_prekey_generations(
            now=now if now is not None else _now(),
            expiry_seconds=PREKEY_GENERATION_EXPIRY_SECONDS,
            keep=PREKEY_GENERATION_RETENTION,
        )

    async def select_for_upload(self, count: int) -> Reservation:
        """Reserve up to ``count`` available prekeys for a future upload."""
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("count must be a non-negative integer")
        selected = await self._store.reserve_prekeys(count)
        ids = tuple(record.prekey_id for record in selected)
        self._owned.update(ids)
        return Reservation(ids, self)

    async def _settle_uploaded(self, ids: Sequence[int]) -> int:
        self._require_owned(ids)
        try:
            return await self._store.mark_prekeys_uploaded(ids)
        finally:
            self._owned.difference_update(ids)

    async def _settle_released(self, ids: Sequence[int]) -> int:
        self._require_owned(ids)
        try:
            return await self._store.release_reservations(ids)
        finally:
            self._owned.difference_update(ids)

    def _require_owned(self, ids: Sequence[int]) -> None:
        foreign = [value for value in ids if value not in self._owned]
        if foreign:
            raise PreKeyLifecycleError(
                "reservation is not owned by this manager: "
                + ", ".join(str(value) for value in foreign)
            )

    async def available_count(self) -> int:
        return await self._store.count_prekeys(uploaded=False, reserved=False)

    async def pending_count(self) -> int:
        return await self._store.count_prekeys(uploaded=False)

    async def uploaded_count(self) -> int:
        return await self._store.count_prekeys(uploaded=True)

    async def reserved_count(self) -> int:
        return await self._store.count_prekeys(reserved=True)


__all__ = [
    "MAX_PREKEY_ID",
    "PREKEY_GENERATION_EXPIRY_SECONDS",
    "PREKEY_GENERATION_RETENTION",
    "PreKeyLifecycleError",
    "PreKeyManager",
    "REFERENCE_BATCH_SIZE",
    "REFERENCE_MIN_PREKEY_COUNT",
    "Reservation",
]
