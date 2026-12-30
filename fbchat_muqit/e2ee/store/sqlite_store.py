"""SQLite KeyStore — production persistence for the E2EE layer (aiosqlite).

Properties required of this store:

- WAL journal mode, ``foreign_keys=ON``, busy timeout;
- explicit schema version with transactional migrations (:mod:`.schema`);
- database file 0600, parent directory 0700 — created and reasserted on open;
- atomic prekey consumption via ``BEGIN IMMEDIATE`` transactions (never
  application-level locking);
- one connection per store instance, no globals, clean idempotent close.

Nothing here interprets key material; blobs go in and out verbatim, sessions
are stored as the JSON of ``SessionRecord.to_structure()``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Iterable, Mapping, Sequence

import aiosqlite

from ..signal.record import SessionRecord
from .keystore import DuplicatePreKeyError, KeyStoreRuntimeError, NoDeviceError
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
from .schema import apply_migrations

_BUSY_TIMEOUT_MS = 5000
_DEVICE_ROW = 1  # singleton device row id


class SQLiteKeyStore:
    """Async SQLite-backed :class:`~fbchat_muqit.e2ee.store.keystore.KeyStore`.

    Create with ``await SQLiteKeyStore.create(path)``; usable as an async
    context manager.  A single instance owns exactly one connection.
    """

    def __init__(self, path: str | os.PathLike[str], *, trust_first_use: bool = True) -> None:
        self._path = Path(path)
        self._trust_first_use = trust_first_use
        self._db: aiosqlite.Connection | None = None
        # Sequences operations on THIS instance's single connection so a
        # multi-statement transaction cannot be interleaved by another
        # coroutine.  Cross-connection atomicity is SQLite's own
        # BEGIN IMMEDIATE locking (no application-level locking there).
        self._txn_lock = asyncio.Lock()

    # -- lifecycle ------------------------------------------------------------

    @classmethod
    async def create(
        cls, path: str | os.PathLike[str], *, trust_first_use: bool = True
    ) -> "SQLiteKeyStore":
        """Open (creating if needed) a store with schema and permissions set."""
        store = cls(path, trust_first_use=trust_first_use)
        await store._open()
        return store

    async def _open(self) -> None:
        path = self._path
        if path.parent.exists():
            _reassert_dir_mode(path.parent)
        else:
            path.parent.mkdir(parents=True, mode=0o700)
            _reassert_dir_mode(path.parent)

        # isolation_level=None → autocommit; transactions are explicit.
        db = await aiosqlite.connect(path, isolation_level=None)
        try:
            await db.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            await db.execute("PRAGMA journal_mode = WAL")
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("PRAGMA synchronous = NORMAL")

            await apply_migrations(db)
        except BaseException:
            await db.close()
            raise

        self._db = db
        # Enforce 0600 on every open (creation or reassertion) before any
        # secrets are read or written through this connection.
        _reassert_file_mode(path)
        _reassert_sidecar_modes(path)

    async def close(self) -> None:
        """Close the connection.  Idempotent."""
        if self._db is not None:
            db, self._db = self._db, None
            await db.close()

    async def __aenter__(self) -> "SQLiteKeyStore":
        if self._db is None:
            await self._open()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    @property
    def path(self) -> Path:
        return self._path

    def _connection(self) -> aiosqlite.Connection:
        if self._db is None:
            raise KeyStoreRuntimeError("store is closed")
        return self._db

    @asynccontextmanager
    async def _write_txn(self) -> AsyncIterator[None]:
        """Explicit BEGIN IMMEDIATE transaction with rollback on any error."""
        db = self._connection()
        async with self._txn_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                await db.execute("ROLLBACK")
                raise
            else:
                await db.execute("COMMIT")

    # -- local device -----------------------------------------------------------

    async def load_device(self) -> DeviceRecord | None:
        db = self._connection()
        async with db.execute(
            "SELECT registration_id, identity_private_key, identity_public_key, "
            "signed_prekey_id, signed_prekey_private_key, signed_prekey_public_key, "
            "signed_prekey_signature, signed_prekey_created_at, next_prekey_id, "
            "device_id, metadata, noise_private_key, noise_public_key "
            "FROM device WHERE id = ?",
            (_DEVICE_ROW,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return DeviceRecord(
            registration_id=row[0],
            identity_private_key=bytes(row[1]),
            identity_public_key=bytes(row[2]),
            signed_prekey_id=row[3],
            signed_prekey_private_key=bytes(row[4]),
            signed_prekey_public_key=bytes(row[5]),
            signed_prekey_signature=bytes(row[6]),
            signed_prekey_created_at=row[7],
            next_prekey_id=row[8],
            device_id=row[9],
            metadata=json.loads(row[10]),
            noise_private_key=None if row[11] is None else bytes(row[11]),
            noise_public_key=None if row[12] is None else bytes(row[12]),
        )

    async def save_device(self, device: DeviceRecord) -> None:
        db = self._connection()
        noise_private_key, noise_public_key = device.require_noise()
        async with self._write_txn():
            await db.execute(
                "INSERT INTO device (id, registration_id, identity_private_key, "
                "identity_public_key, signed_prekey_id, signed_prekey_private_key, "
                "signed_prekey_public_key, signed_prekey_signature, "
                "signed_prekey_created_at, next_prekey_id, device_id, metadata, "
                "noise_private_key, noise_public_key, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET registration_id = excluded.registration_id, "
                "identity_private_key = excluded.identity_private_key, "
                "identity_public_key = excluded.identity_public_key, "
                "signed_prekey_id = excluded.signed_prekey_id, "
                "signed_prekey_private_key = excluded.signed_prekey_private_key, "
                "signed_prekey_public_key = excluded.signed_prekey_public_key, "
                "signed_prekey_signature = excluded.signed_prekey_signature, "
                "signed_prekey_created_at = excluded.signed_prekey_created_at, "
                # Monotonic cursor: a stale record must never rewind it.
                "next_prekey_id = MAX(device.next_prekey_id, excluded.next_prekey_id), "
                "device_id = excluded.device_id, metadata = excluded.metadata, "
                "noise_private_key = excluded.noise_private_key, "
                "noise_public_key = excluded.noise_public_key, "
                "updated_at = excluded.updated_at",
                (
                    _DEVICE_ROW,
                    device.registration_id,
                    device.identity_private_key,
                    device.identity_public_key,
                    device.signed_prekey_id,
                    device.signed_prekey_private_key,
                    device.signed_prekey_public_key,
                    device.signed_prekey_signature,
                    device.signed_prekey_created_at,
                    device.next_prekey_id,
                    device.device_id,
                    json.dumps(device.metadata),
                    noise_private_key,
                    noise_public_key,
                    now(),
                ),
            )
            # Mirror the inline signed prekey so receive/session setup can load
            # it by id.  Same transaction: the two rows cannot diverge.
            await db.execute(
                "INSERT INTO signed_prekeys (signed_prekey_id, private_key, "
                "public_key, signature, created_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (signed_prekey_id) DO UPDATE SET "
                "private_key = excluded.private_key, "
                "public_key = excluded.public_key, "
                "signature = excluded.signature, "
                "created_at = excluded.created_at",
                (
                    device.signed_prekey_id,
                    device.signed_prekey_private_key,
                    device.signed_prekey_public_key,
                    device.signed_prekey_signature,
                    device.signed_prekey_created_at,
                ),
            )

    async def allocate_prekey_id(self) -> int:
        (allocated,) = await self.allocate_prekey_ids(1)
        return allocated

    async def allocate_prekey_ids(self, count: int) -> tuple[int, ...]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("count must be a non-negative integer")
        if count == 0:
            return ()
        db = self._connection()
        async with self._write_txn():
            async with db.execute(
                "SELECT next_prekey_id FROM device WHERE id = ?", (_DEVICE_ROW,)
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                raise NoDeviceError("no device stored")
            first = int(row[0])
            last = first + count - 1
            if first < 1 or last > MAX_PREKEY_ID:
                raise OverflowError(
                    f"prekey id block {first}..{last} is outside 1..{MAX_PREKEY_ID}"
                )
            await db.execute(
                "UPDATE device SET next_prekey_id = ?, updated_at = ? WHERE id = ?",
                (last + 1, now(), _DEVICE_ROW),
            )
        return tuple(range(first, last + 1))

    # -- one-time prekeys ----------------------------------------------------------

    async def insert_prekeys(
        self, records: Iterable[OneTimePreKey], *, generation_id: int = 0
    ) -> None:
        db = self._connection()
        rows = [
            (
                r.prekey_id, r.private_key, r.public_key,
                1 if r.uploaded else 0, 1 if r.reserved else 0, now(),
                generation_id,
            )
            for r in records
        ]
        if not rows:
            return
        async with self._write_txn():
            try:
                await db.executemany(
                    "INSERT INTO prekeys (prekey_id, private_key, public_key, uploaded, "
                    "reserved, created_at, generation_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            except sqlite3.IntegrityError as exc:
                # Normalized so callers need not know the backend.
                raise DuplicatePreKeyError("prekey id already stored") from exc

    async def record_prekey_generation(self, created_at: int) -> int:
        db = self._connection()
        async with self._write_txn():
            cursor = await db.execute(
                "INSERT INTO prekey_generations (created_at) VALUES (?)",
                (int(created_at),),
            )
            return int(cursor.lastrowid)

    async def prekey_generations(self) -> tuple[tuple[int, int], ...]:
        db = self._connection()
        async with db.execute(
            "SELECT generation_id, created_at FROM prekey_generations "
            "ORDER BY generation_id ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        return tuple((int(r[0]), int(r[1])) for r in rows)

    async def clear_expired_prekey_generations(
        self, *, now: int, expiry_seconds: int, keep: int
    ) -> int:
        generations = await self.prekey_generations()
        # MAWPreKeysCleaner tests generation i+keep, not i:
        #   happenedWithin(generations[i + 2].timestamp, EXPIRATION)
        # so a generation is only expired once the later generation that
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
        db = self._connection()
        placeholders = ",".join("?" for _ in expired)
        async with self._write_txn():
            # Reserved rows are claimed by an in-flight operation; deleting one
            # would strand the claim.
            cursor = await db.execute(
                f"DELETE FROM prekeys WHERE generation_id IN ({placeholders}) "
                "AND reserved = 0",
                expired,
            )
            deleted = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
            # Keep a generation row while any key still points at it, so the
            # remainder stays eligible for a later cleanup rather than orphaned.
            await db.execute(
                f"DELETE FROM prekey_generations WHERE generation_id IN "
                f"({placeholders}) AND generation_id NOT IN "
                "(SELECT DISTINCT generation_id FROM prekeys)",
                expired,
            )
        return deleted

    async def take_prekey(self) -> OneTimePreKey | None:
        reserved = await self.reserve_prekeys(1)
        return reserved[0] if reserved else None

    async def reserve_prekeys(self, limit: int) -> tuple[OneTimePreKey, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        if limit == 0:
            return ()
        db = self._connection()
        async with self._write_txn():
            async with db.execute(
                "SELECT prekey_id, private_key, public_key FROM prekeys "
                "WHERE uploaded = 0 AND reserved = 0 ORDER BY prekey_id LIMIT ?",
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()
            if not rows:
                return ()
            ids = [int(row[0]) for row in rows]
            placeholders = ",".join("?" for _ in ids)
            await db.execute(
                f"UPDATE prekeys SET reserved = 1 WHERE prekey_id IN ({placeholders})",
                ids,
            )
        return tuple(
            OneTimePreKey(int(row[0]), bytes(row[1]), bytes(row[2]),
                          uploaded=False, reserved=True)
            for row in rows
        )

    async def release_reservations(self, prekey_ids: Sequence[int]) -> int:
        ids = [int(value) for value in prekey_ids]
        if not ids:
            return 0
        db = self._connection()
        placeholders = ",".join("?" for _ in ids)
        async with self._write_txn():
            cursor = await db.execute(
                f"UPDATE prekeys SET reserved = 0 "
                f"WHERE prekey_id IN ({placeholders}) AND reserved = 1",
                ids,
            )
            return cursor.rowcount or 0

    async def mark_prekeys_uploaded(self, prekey_ids: Sequence[int]) -> int:
        ids = [int(value) for value in prekey_ids]
        if not ids:
            return 0
        db = self._connection()
        placeholders = ",".join("?" for _ in ids)
        async with self._write_txn():
            # `reserved = 1` is required: available -> uploaded is not a legal
            # transition.  Only a locally reserved key may become uploaded.
            cursor = await db.execute(
                f"UPDATE prekeys SET uploaded = 1, reserved = 0 "
                f"WHERE prekey_id IN ({placeholders}) AND uploaded = 0 AND reserved = 1",
                ids,
            )
            return cursor.rowcount or 0

    async def pending_prekeys(self, limit: int | None = None) -> tuple[OneTimePreKey, ...]:
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError("limit must be None or a non-negative integer")
        db = self._connection()
        query = (
            "SELECT prekey_id, private_key, public_key, uploaded, reserved FROM prekeys "
            "WHERE uploaded = 0 ORDER BY prekey_id"
        )
        params: tuple = ()
        if limit is not None:
            query += " LIMIT ?"
            params = (limit,)
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
        return tuple(
            OneTimePreKey(int(row[0]), bytes(row[1]), bytes(row[2]),
                          uploaded=bool(row[3]), reserved=bool(row[4]))
            for row in rows
        )

    async def get_prekey(self, prekey_id: int) -> OneTimePreKey | None:
        db = self._connection()
        async with db.execute(
            "SELECT prekey_id, private_key, public_key, uploaded, reserved "
            "FROM prekeys WHERE prekey_id = ?",
            (prekey_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return OneTimePreKey(
            int(row[0]), bytes(row[1]), bytes(row[2]),
            uploaded=bool(row[3]), reserved=bool(row[4]),
        )

    async def remove_prekey(self, prekey_id: int) -> None:
        db = self._connection()
        async with self._write_txn():
            await db.execute("DELETE FROM prekeys WHERE prekey_id = ?", (prekey_id,))

    async def count_prekeys(
        self, uploaded: bool | None = None, *, reserved: bool | None = None
    ) -> int:
        db = self._connection()
        clauses: list[str] = []
        params: list = []
        if uploaded is not None:
            clauses.append("uploaded = ?")
            params.append(1 if uploaded else 0)
        if reserved is not None:
            clauses.append("reserved = ?")
            params.append(1 if reserved else 0)
        query = "SELECT COUNT(*) FROM prekeys"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        async with db.execute(query, tuple(params)) as cursor:
            row = await cursor.fetchone()
        return int(row[0])

    # -- signed prekeys ---------------------------------------------------------------

    async def put_signed_prekey(self, record: SignedPreKey) -> None:
        db = self._connection()
        async with self._write_txn():
            await db.execute(
                "INSERT INTO signed_prekeys (signed_prekey_id, private_key, "
                "public_key, signature, created_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (signed_prekey_id) DO UPDATE SET private_key = excluded.private_key, "
                "public_key = excluded.public_key, signature = excluded.signature, "
                "created_at = excluded.created_at",
                (
                    record.signed_prekey_id,
                    record.private_key,
                    record.public_key,
                    record.signature,
                    record.created_at,
                ),
            )

    async def get_signed_prekey(self, signed_prekey_id: int) -> SignedPreKey | None:
        db = self._connection()
        async with db.execute(
            "SELECT signed_prekey_id, private_key, public_key, signature, created_at "
            "FROM signed_prekeys WHERE signed_prekey_id = ?",
            (signed_prekey_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is not None:
            return SignedPreKey(
                int(row[0]), bytes(row[1]), bytes(row[2]), bytes(row[3]), int(row[4])
            )
        # Stores written before the signed-prekey mirror existed still carry
        # authoritative material inline on the device row.
        device = await self.load_device()
        if device is None or device.signed_prekey_id != signed_prekey_id:
            return None
        return SignedPreKey(
            device.signed_prekey_id,
            device.signed_prekey_private_key,
            device.signed_prekey_public_key,
            device.signed_prekey_signature,
            device.signed_prekey_created_at,
        )

    # -- sessions ------------------------------------------------------------------------

    async def put_session(self, address: str, record: SessionRecord) -> None:
        db = self._connection()
        structure = json.dumps(record.to_structure())
        async with self._write_txn():
            await db.execute(
                "INSERT INTO sessions (address, record, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT (address) DO UPDATE SET record = excluded.record, "
                "updated_at = excluded.updated_at",
                (address, structure, now()),
            )

    async def get_session(self, address: str) -> SessionRecord | None:
        db = self._connection()
        async with db.execute(
            "SELECT record FROM sessions WHERE address = ?", (address,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return SessionRecord.from_structure(json.loads(row[0]))

    async def delete_session(self, address: str) -> None:
        db = self._connection()
        async with self._write_txn():
            await db.execute("DELETE FROM sessions WHERE address = ?", (address,))

    async def session_addresses(self) -> tuple[str, ...]:
        db = self._connection()
        async with db.execute("SELECT address FROM sessions ORDER BY address") as cursor:
            rows = await cursor.fetchall()
        return tuple(row[0] for row in rows)

    # -- remote identities -----------------------------------------------------------------

    async def save_identity(self, address: str, identity_key: bytes) -> IdentitySaveResult:
        db = self._connection()
        identity_key = bytes(identity_key)
        async with self._write_txn():
            async with db.execute(
                "SELECT identity_key, first_seen FROM identities WHERE address = ?",
                (address,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                if not self._trust_first_use:
                    return IdentitySaveResult(
                        IdentitySaveStatus.REJECTED, None, identity_key
                    )
                stamp = now()
                await db.execute(
                    "INSERT INTO identities (address, identity_key, first_seen, "
                    "last_seen) VALUES (?, ?, ?, ?)",
                    (address, identity_key, stamp, stamp),
                )
                return IdentitySaveResult(
                    IdentitySaveStatus.CREATED, identity_key, identity_key
                )
            stored_key = bytes(row[0])
            if stored_key == identity_key:
                await db.execute(
                    "UPDATE identities SET last_seen = ? WHERE address = ?",
                    (now(), address),
                )
                return IdentitySaveResult(
                    IdentitySaveStatus.UNCHANGED, stored_key, identity_key
                )
            # Changed: detectable, never overwritten, row untouched.
            return IdentitySaveResult(
                IdentitySaveStatus.CHANGED, stored_key, identity_key
            )

    async def get_identity(self, address: str) -> StoredIdentity | None:
        db = self._connection()
        async with db.execute(
            "SELECT address, identity_key, first_seen, last_seen FROM identities "
            "WHERE address = ?",
            (address,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return StoredIdentity(row[0], bytes(row[1]), int(row[2]), int(row[3]))

    async def delete_identity(self, address: str) -> None:
        db = self._connection()
        async with self._write_txn():
            await db.execute("DELETE FROM identities WHERE address = ?", (address,))

    # -- recipient device cache ----------------------------------------------------------------

    async def put_device_info(
        self, owner: str, device_id: int, info: Mapping[str, str]
    ) -> None:
        db = self._connection()
        async with self._write_txn():
            await db.execute(
                "INSERT INTO recipient_devices (owner, device_id, info, "
                "refreshed_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (owner, device_id) DO UPDATE SET info = excluded.info, "
                "refreshed_at = excluded.refreshed_at",
                (owner, device_id, json.dumps(dict(info)), now()),
            )

    async def get_devices(self, owner: str) -> tuple[DeviceInfo, ...]:
        db = self._connection()
        async with db.execute(
            "SELECT owner, device_id, info, refreshed_at FROM recipient_devices "
            "WHERE owner = ? ORDER BY device_id",
            (owner,),
        ) as cursor:
            rows = await cursor.fetchall()
        return tuple(
            DeviceInfo(row[0], int(row[1]), json.loads(row[2]), int(row[3]))
            for row in rows
        )

    async def clear_devices(self, owner: str | None = None) -> None:
        db = self._connection()
        async with self._write_txn():
            if owner is None:
                await db.execute("DELETE FROM recipient_devices")
            else:
                await db.execute("DELETE FROM recipient_devices WHERE owner = ?", (owner,))

    # -- introspection (tests / tooling; never dumps key material) --------------------------

    async def schema_version(self) -> int | None:
        db = self._connection()
        async with db.execute("SELECT MAX(version) FROM schema_version") as cursor:
            row = await cursor.fetchone()
        return None if row is None or row[0] is None else int(row[0])


# -- helpers ---------------------------------------------------------------------


async def _fetchone(db: aiosqlite.Connection, sql: str, params: tuple):
    async with db.execute(sql, params) as cursor:
        return await cursor.fetchone()


def _reassert_file_mode(path: Path) -> None:
    os.chmod(path, 0o600)
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode != 0o600:
        raise KeyStoreRuntimeError(
            f"cannot secure key store file {path.name}: mode is 0{mode:o}, want 0600"
        )


def _reassert_dir_mode(path: Path) -> None:
    os.chmod(path, 0o700)
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode != 0o700:
        raise KeyStoreRuntimeError(
            f"cannot secure key store directory {path}: mode is 0{mode:o}, want 0700"
        )


def _reassert_sidecar_modes(path: Path) -> None:
    """WAL/SHM files hold the same secrets; secure them when present."""
    for suffix in ("-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists():
            os.chmod(sidecar, 0o600)


__all__ = ["KeyStoreRuntimeError", "SQLiteKeyStore"]
