"""KeyStore protocol: the storage boundary of the E2EE layer.

The Signal implementation (:mod:`fbchat_muqit.e2ee.signal`) knows nothing
about persistence; everything durable crosses this small explicit interface.
Two implementations exist:

- :class:`~fbchat_muqit.e2ee.store.memory_store.MemoryKeyStore` — in-memory,
  for tests;
- :class:`~fbchat_muqit.e2ee.store.sqlite_store.SQLiteKeyStore` — async
  SQLite (aiosqlite) production persistence.
"""

from __future__ import annotations

from typing import Mapping, Protocol, Sequence, runtime_checkable

from ..signal.record import SessionRecord
from .records import (
    DeviceInfo,
    DeviceRecord,
    IdentitySaveResult,
    OneTimePreKey,
    SignedPreKey,
    StoredIdentity,
)


class KeyStoreError(Exception):
    """Base class for KeyStore failures."""


class NoDeviceError(KeyStoreError):
    """The operation requires a stored local device and none exists."""

class DuplicatePreKeyError(KeyStoreError):
    """A prekey id already exists in the store.

    Both implementations raise this for a duplicate insert, so callers do not
    have to handle backend-specific exception types.
    """


class SchemaTooNewError(KeyStoreError):
    """The on-disk schema was written by a NEWER implementation."""


class KeyStoreRuntimeError(KeyStoreError):
    """Operation attempted on a closed or unusable store instance."""


@runtime_checkable
class DeviceLoader(Protocol):
    """Read-only local-device dependency required by Noise connection setup."""

    async def load_device(self) -> DeviceRecord | None:
        """Load the stored local device, without implying write capability."""
        ...


@runtime_checkable
class KeyStore(Protocol):
    """Durable E2EE state: local device, prekeys, signed prekeys, sessions,
    remote identities, recipient-device cache."""

    # -- lifecycle -------------------------------------------------------------

    async def close(self) -> None:
        """Release resources.  Must be idempotent."""
        ...

    # -- local device ------------------------------------------------------------

    async def load_device(self) -> DeviceRecord | None:
        """The stored local device record, or None before registration."""
        ...

    async def save_device(self, device: DeviceRecord) -> None:
        """Store (or replace) the local device record atomically.

        ``next_prekey_id`` is monotonic: a save carrying an older cursor never
        rewinds the stored one.  The signed prekey is mirrored into the
        signed-prekey store so receive/session setup can load it.
        """
        ...

    # -- one-time prekeys ----------------------------------------------------------

    async def allocate_prekey_id(self) -> int:
        """Atomically reserve the next prekey id from the device's
        allocation state.  Raises NoDeviceError without a stored device."""
        ...

    async def allocate_prekey_ids(self, count: int) -> tuple[int, ...]:
        """Atomically reserve a contiguous block of ``count`` prekey ids.

        Equivalent to ``count`` calls to :meth:`allocate_prekey_id` but in a
        single transaction, so a concurrent allocator cannot interleave.
        Raises NoDeviceError without a stored device and OverflowError when
        the block would exceed the 24-bit wire range.
        """
        ...

    async def insert_prekeys(self, records: Sequence[OneTimePreKey]) -> None:
        """Insert one-time prekeys (unuploaded) in one transaction.

        Raises :class:`DuplicatePreKeyError` if any id already exists; the
        whole batch is rolled back.
        """
        ...

    async def record_prekey_generation(self, created_at: int) -> int:
        """Record a prekey generation (one batch created together).

        Returns the new generation id.  Retention works per generation, so a
        caller that generates a batch should stamp it once with this id.
        """
        ...

    async def prekey_generations(self) -> tuple[tuple[int, int], ...]:
        """``(generation_id, created_at)`` for every recorded generation,
        ordered by id ascending."""
        ...

    async def clear_expired_prekey_generations(
        self, *, now: int, expiry_seconds: int, keep: int
    ) -> int:
        """Delete keys belonging to expired generations.

        A generation is expired when it is older than ``expiry_seconds`` *and*
        at least ``keep`` newer generations exist — the two conditions
        ``MAWPreKeysCleaner`` applies.  Returns the number of keys deleted.
        Generation ``0`` (legacy rows) is never expired.
        """
        ...

    async def take_prekey(self) -> OneTimePreKey | None:
        """Atomically *reserve* one available prekey and return it.

        Reservation is local only: it prevents two consumers from selecting
        the same key, but it does **not** mark the key as uploaded.  The key
        remains ``uploaded=False`` until the server accepts an upload batch
        containing it (:meth:`mark_prekeys_uploaded`).

        The record is never deleted here — its private key must remain
        available to decrypt the incoming PreKeySignalMessage that uses it;
        call :meth:`remove_prekey` after that.  Returns None when no
        unreserved, unuploaded prekey exists.
        """
        ...

    async def reserve_prekeys(self, limit: int) -> tuple[OneTimePreKey, ...]:
        """Atomically reserve up to ``limit`` available prekeys.

        Returns them in ascending id order.  Same reservation semantics as
        :meth:`take_prekey`.
        """
        ...

    async def release_reservations(self, prekey_ids: Sequence[int]) -> int:
        """Clear the reservation flag on exactly these ids.

        Used when a planned operation did not happen; uploaded state is never
        changed.  Returns the number of rows released.
        """
        ...

    async def mark_prekeys_uploaded(self, prekey_ids: Sequence[int]) -> int:
        """Mark exactly these prekeys as accepted by the server.

        Only rows that are currently **reserved** and not yet uploaded are
        affected, so an unreserved key can never jump from available straight
        to uploaded.  This is the only operation that may set ``uploaded=True``
        and it must only be called after a successful upload.  Returns the
        number of rows updated.
        """
        ...

    async def pending_prekeys(self, limit: int | None = None) -> tuple[OneTimePreKey, ...]:
        """Read-only: unuploaded prekeys in ascending id order.

        ``limit`` must be ``None`` or non-negative; negative values raise
        :class:`ValueError` in every implementation.
        """
        ...

    async def get_prekey(self, prekey_id: int) -> OneTimePreKey | None:
        """Load the exact prekey referenced by an incoming Signal message."""
        ...

    async def remove_prekey(self, prekey_id: int) -> None:
        """Delete a consumed prekey."""
        ...

    async def count_prekeys(
        self, uploaded: bool | None = None, *, reserved: bool | None = None
    ) -> int:
        """Number of stored prekeys matching the given flags.

        ``None`` means "do not filter on this flag"; the two filters combine
        with AND.  With both ``None`` this counts every stored row.
        """
        ...

    # -- signed prekeys --------------------------------------------------------------

    async def put_signed_prekey(self, record: SignedPreKey) -> None: ...
    async def get_signed_prekey(self, signed_prekey_id: int) -> SignedPreKey | None:
        """The stored signed prekey for this id.

        Implementations also fall back to the local device record, whose
        inline signed-prekey material is authoritative for the single
        non-rotated key.  This keeps pre-existing stores usable without a
        rewrite and does not imply rotation support.
        """
        ...

    # -- sessions ----------------------------------------------------------------------

    async def put_session(self, address: str, record: SessionRecord) -> None: ...
    async def get_session(self, address: str) -> SessionRecord | None: ...
    async def delete_session(self, address: str) -> None: ...
    async def session_addresses(self) -> tuple[str, ...]: ...

    # -- remote identities ----------------------------------------------------------------

    async def save_identity(self, address: str, identity_key: bytes) -> IdentitySaveResult:
        """Record an observed remote identity key under the trust policy.

        A changed key is DETECTED but never silently overwrites the stored
        one; the returned result carries both keys.
        """
        ...

    async def get_identity(self, address: str) -> StoredIdentity | None: ...

    async def delete_identity(self, address: str) -> None:
        """Remove a stored remote identity.

        Needed by the identity-change notification path: the reference deletes
        every identity and session for the user when the server says its keys
        changed, so the next message re-establishes
        from fresh material instead of failing on stale state.
        """
        ...

    # -- recipient device cache ----------------------------------------------------------

    async def put_device_info(self, owner: str, device_id: int, info: Mapping[str, str]) -> None: ...
    async def get_devices(self, owner: str) -> tuple[DeviceInfo, ...]: ...
    async def clear_devices(self, owner: str | None = None) -> None:
        """Invalidation path: drop the cache for one owner or everyone."""
        ...


__all__ = [
    "DeviceLoader",
    "DuplicatePreKeyError",
    "KeyStore",
    "KeyStoreError",
    "KeyStoreRuntimeError",
    "NoDeviceError",
    "SchemaTooNewError",
]
