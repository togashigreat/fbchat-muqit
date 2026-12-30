"""In-memory KeyStore — same protocol as SQLiteKeyStore, for tests.

Sessions are round-tripped through ``SessionRecord.to_structure()`` /
``from_structure()`` exactly like the SQLite implementation, so serialization
bugs surface in every test run rather than only against disk.  Concurrency
safety comes from an ``asyncio.Lock`` (in-memory, single process — the SQLite
implementation relies on database transactions instead).
"""

from __future__ import annotations

import asyncio
import json
from typing import Iterable, Mapping, Sequence

from ..signal.record import SessionRecord
from .records import (
    MAX_PREKEY_ID,
    DeviceInfo,
    DeviceRecord,
    IdentitySaveResult,
    IdentitySaveStatus,
    OneTimePreKey,
    SignedPreKey,
    StoredIdentity,
    now,
)
from .keystore import DuplicatePreKeyError, NoDeviceError


class MemoryKeyStore:
    """Ephemeral KeyStore implementing the full :class:`KeyStore` protocol."""

    def __init__(self, *, trust_first_use: bool = True) -> None:
        self._trust_first_use = trust_first_use
        self._device: DeviceRecord | None = None
        self._prekeys: dict[int, OneTimePreKey] = {}
        self._prekey_generation: dict[int, int] = {}
        self._prekey_generations: list[tuple[int, int]] = []
        self._next_generation_id = 1
        self._signed_prekeys: dict[int, SignedPreKey] = {}
        self._sessions: dict[str, dict] = {}  # address -> structure
        self._identities: dict[str, StoredIdentity] = {}
        self._devices: dict[tuple[str, int], DeviceInfo] = {}
        self._lock = asyncio.Lock()

    async def close(self) -> None:  # pragma: no cover - nothing to release
        return None

    # -- local device ----------------------------------------------------------

    async def load_device(self) -> DeviceRecord | None:
        return self._device

    async def save_device(self, device: DeviceRecord) -> None:
        device.require_noise()
        async with self._lock:
            stored = device.to_structure()
            current = self._device
            if current is not None:
                # Monotonic cursor, matching the SQLite MAX() upsert.
                stored["next_prekey_id"] = max(
                    current.next_prekey_id, device.next_prekey_id
                )
            self._device = DeviceRecord.from_structure(stored)
            self._signed_prekeys[device.signed_prekey_id] = SignedPreKey(
                device.signed_prekey_id,
                device.signed_prekey_private_key,
                device.signed_prekey_public_key,
                device.signed_prekey_signature,
                device.signed_prekey_created_at,
            )

    async def allocate_prekey_id(self) -> int:
        (allocated,) = await self.allocate_prekey_ids(1)
        return allocated

    async def allocate_prekey_ids(self, count: int) -> tuple[int, ...]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("count must be a non-negative integer")
        if count == 0:
            return ()
        async with self._lock:
            if self._device is None:
                raise NoDeviceError("no device stored")
            first = self._device.next_prekey_id
            last = first + count - 1
            if first < 1 or last > MAX_PREKEY_ID:
                raise OverflowError(
                    f"prekey id block {first}..{last} is outside 1..{MAX_PREKEY_ID}"
                )
            self._device = DeviceRecord.from_structure(
                {**self._device.to_structure(), "next_prekey_id": last + 1}
            )
            return tuple(range(first, last + 1))

    # -- one-time prekeys ---------------------------------------------------------

    async def insert_prekeys(
        self, records: Iterable[OneTimePreKey], *, generation_id: int = 0
    ) -> None:
        async with self._lock:
            copies = [OneTimePreKey.from_structure(record.to_structure()) for record in records]
            # Validate the whole batch before mutating, so a duplicate leaves
            # the store untouched — matching the SQLite transaction.
            seen: set[int] = set()
            for copy in copies:
                if copy.prekey_id in self._prekeys or copy.prekey_id in seen:
                    raise DuplicatePreKeyError("prekey id already stored")
                seen.add(copy.prekey_id)
            for copy in copies:
                self._prekeys[copy.prekey_id] = copy
                self._prekey_generation[copy.prekey_id] = generation_id

    async def record_prekey_generation(self, created_at: int) -> int:
        async with self._lock:
            generation_id = self._next_generation_id
            self._next_generation_id += 1
            self._prekey_generations.append((generation_id, int(created_at)))
            return generation_id

    async def prekey_generations(self) -> tuple[tuple[int, int], ...]:
        async with self._lock:
            return tuple(self._prekey_generations)

    async def clear_expired_prekey_generations(
        self, *, now: int, expiry_seconds: int, keep: int
    ) -> int:
        async with self._lock:
            generations = list(self._prekey_generations)
            # MAWPreKeysCleaner tests generation i+keep, not i:
            #   happenedWithin(generations[i + 2].timestamp, EXPIRATION)
            # so a generation is only expired once the *later* generation that
            # supersedes it is itself older than the window.  Testing i's own
            # timestamp would delete keys Messenger still keeps.
            expired = [
                generation_id
                for index, (generation_id, _created_at) in enumerate(generations)
                if index + keep < len(generations)
                and abs(now - generations[index + keep][1]) > expiry_seconds
            ]
            if not expired:
                return 0
            doomed = set(expired)
            removed = [
                prekey_id for prekey_id, gen in self._prekey_generation.items()
                if gen in doomed and prekey_id in self._prekeys
                and not self._prekeys[prekey_id].reserved
            ]
            for prekey_id in removed:
                del self._prekeys[prekey_id]
                del self._prekey_generation[prekey_id]
            # A generation keeps its row while any key (e.g. a reserved one)
            # still points at it, so leftover keys stay eligible for a later
            # cleanup instead of being orphaned.
            still_used = {
                gen for gen in self._prekey_generation.values() if gen in doomed
            }
            self._prekey_generations = [
                g for g in generations if g[0] not in doomed or g[0] in still_used
            ]
            return len(removed)

    async def take_prekey(self) -> OneTimePreKey | None:
        reserved = await self.reserve_prekeys(1)
        return reserved[0] if reserved else None

    async def reserve_prekeys(self, limit: int) -> tuple[OneTimePreKey, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        if limit == 0:
            return ()
        async with self._lock:
            available = sorted(
                (k for k in self._prekeys.values() if not k.uploaded and not k.reserved),
                key=lambda k: k.prekey_id,
            )[:limit]
            for record in available:
                record.reserved = True
            return tuple(
                OneTimePreKey.from_structure(record.to_structure()) for record in available
            )

    async def release_reservations(self, prekey_ids: Sequence[int]) -> int:
        released = 0
        async with self._lock:
            for prekey_id in prekey_ids:
                record = self._prekeys.get(int(prekey_id))
                if record is not None and record.reserved:
                    record.reserved = False
                    released += 1
        return released

    async def mark_prekeys_uploaded(self, prekey_ids: Sequence[int]) -> int:
        updated = 0
        async with self._lock:
            for prekey_id in prekey_ids:
                record = self._prekeys.get(int(prekey_id))
                # Only a reserved key may become uploaded.
                if record is not None and not record.uploaded and record.reserved:
                    record.uploaded = True
                    record.reserved = False
                    updated += 1
        return updated

    async def pending_prekeys(self, limit: int | None = None) -> tuple[OneTimePreKey, ...]:
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError("limit must be None or a non-negative integer")
        records = sorted(
            (k for k in self._prekeys.values() if not k.uploaded),
            key=lambda k: k.prekey_id,
        )
        if limit is not None:
            records = records[:limit]
        return tuple(
            OneTimePreKey.from_structure(record.to_structure()) for record in records
        )

    async def get_prekey(self, prekey_id: int) -> OneTimePreKey | None:
        record = self._prekeys.get(prekey_id)
        return None if record is None else OneTimePreKey.from_structure(record.to_structure())

    async def remove_prekey(self, prekey_id: int) -> None:
        async with self._lock:
            self._prekeys.pop(prekey_id, None)
            # Drop the generation stamp too: a consumed key must not leave an
            # entry behind that later cleanup would try to delete again.
            self._prekey_generation.pop(prekey_id, None)

    async def count_prekeys(
        self, uploaded: bool | None = None, *, reserved: bool | None = None
    ) -> int:
        return sum(
            1
            for record in self._prekeys.values()
            if (uploaded is None or record.uploaded == uploaded)
            and (reserved is None or record.reserved == reserved)
        )

    # -- signed prekeys -------------------------------------------------------------

    async def put_signed_prekey(self, record: SignedPreKey) -> None:
        self._signed_prekeys[record.signed_prekey_id] = SignedPreKey.from_structure(
            record.to_structure()
        )

    async def get_signed_prekey(self, signed_prekey_id: int) -> SignedPreKey | None:
        record = self._signed_prekeys.get(signed_prekey_id)
        if record is not None:
            return SignedPreKey.from_structure(record.to_structure())
        device = self._device
        if device is None or device.signed_prekey_id != signed_prekey_id:
            return None
        return SignedPreKey(
            device.signed_prekey_id,
            device.signed_prekey_private_key,
            device.signed_prekey_public_key,
            device.signed_prekey_signature,
            device.signed_prekey_created_at,
        )

    # -- sessions ---------------------------------------------------------------------

    async def put_session(self, address: str, record: SessionRecord) -> None:
        # Round-trip through the structure: the serialization boundary is
        # exercised identically to the SQLite store.
        self._sessions[address] = json.loads(json.dumps(record.to_structure()))

    async def get_session(self, address: str) -> SessionRecord | None:
        structure = self._sessions.get(address)
        return None if structure is None else SessionRecord.from_structure(structure)

    async def delete_session(self, address: str) -> None:
        self._sessions.pop(address, None)

    async def session_addresses(self) -> tuple[str, ...]:
        return tuple(sorted(self._sessions))

    # -- remote identities -----------------------------------------------------------------

    async def save_identity(self, address: str, identity_key: bytes) -> IdentitySaveResult:
        async with self._lock:
            stored = self._identities.get(address)
            if stored is None:
                if not self._trust_first_use:
                    return IdentitySaveResult(
                        IdentitySaveStatus.REJECTED, None, identity_key
                    )
                stamp = now()
                self._identities[address] = StoredIdentity(
                    address, bytes(identity_key), stamp, stamp
                )
                return IdentitySaveResult(
                    IdentitySaveStatus.CREATED, bytes(identity_key), identity_key
                )
            if stored.identity_key == identity_key:
                stored.last_seen = now()
                return IdentitySaveResult(
                    IdentitySaveStatus.UNCHANGED, stored.identity_key, identity_key
                )
            # Changed key: detectable, never silently overwritten.
            return IdentitySaveResult(
                IdentitySaveStatus.CHANGED, stored.identity_key, identity_key
            )

    async def get_identity(self, address: str) -> StoredIdentity | None:
        stored = self._identities.get(address)
        return None if stored is None else StoredIdentity.from_structure(stored.to_structure())

    async def delete_identity(self, address: str) -> None:
        async with self._lock:
            self._identities.pop(address, None)

    # -- recipient device cache --------------------------------------------------------------------

    async def put_device_info(
        self, owner: str, device_id: int, info: Mapping[str, str]
    ) -> None:
        self._devices[(owner, device_id)] = DeviceInfo(
            owner, device_id, dict(info), now()
        )

    async def get_devices(self, owner: str) -> tuple[DeviceInfo, ...]:
        return tuple(
            DeviceInfo.from_structure(d.to_structure())
            for _, d in sorted(self._devices.items())
            if d.owner == owner
        )

    async def clear_devices(self, owner: str | None = None) -> None:
        if owner is None:
            self._devices.clear()
            return
        for key in [k for k in self._devices if k[0] == owner]:
            del self._devices[key]


__all__ = ["MemoryKeyStore"]
