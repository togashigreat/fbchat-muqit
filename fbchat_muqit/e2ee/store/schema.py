"""SQLite schema and migration mechanism for the E2EE KeyStore.

The schema version lives in an explicit ``schema_version`` table (and in the
``PRAGMA user_version`` for tooling).  Each migration is a tuple
``(version, statements)``; opening a store applies every migration newer than
the stored version inside one transaction each, then records the new version.

Version history:

1. initial tables — device (singleton), prekeys, signed_prekeys, sessions,
   identities, recipient_devices.
2. add nullable raw Noise keypair columns to ``device``; nullable is required
   for non-destructive upgrades of existing version-1 rows.
3. add ``prekeys.reserved`` so a local reservation is distinct from server
   acceptance; existing rows default to not-reserved.
4. rebuild ``prekeys`` with a CHECK forbidding ``uploaded = 1 AND reserved = 1``;
   pre-existing conflicting rows are normalized to uploaded.
5. add ``prekeys.generation_id`` and ``prekey_generations`` so prekey retention
   expires whole batches; existing prekeys stay in generation 0.

A version-1 device row may therefore load without Noise material.  The store
write path requires a complete pair for all newly saved device records.

```python
SCHEMA_VERSION = 5
```

The migration is intentionally additive and does not synthesize or replace
legacy identity material.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Union

import aiosqlite

from .keystore import SchemaTooNewError

SCHEMA_VERSION = 5

#: A migration step is either a SQL statement or a coroutine function taking
#: the connection (used when the statement must adapt to existing schema).
MigrationStep = Union[str, Callable[[aiosqlite.Connection], Awaitable[None]]]


async def _add_prekey_reserved_column(db: aiosqlite.Connection) -> None:
    """Add ``prekeys.reserved`` when the table exists.

    Partial version-1 databases (as exercised by the migration tests) may not
    have the ``prekeys`` table at all; adding a column to a missing table is
    not an error worth failing the upgrade over.
    """
    async with db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='prekeys'"
    ) as cursor:
        if await cursor.fetchone() is None:
            return
    async with db.execute("PRAGMA table_info(prekeys)") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}
    if "reserved" in columns:
        return
    await db.execute(
        "ALTER TABLE prekeys ADD COLUMN reserved INTEGER NOT NULL DEFAULT 0 "
        "CHECK (reserved IN (0, 1))"
    )


async def _enforce_prekey_state_check(db: aiosqlite.Connection) -> None:
    """Rebuild ``prekeys`` with a two-column state CHECK.

    SQLite cannot add a table-level CHECK with ``ALTER TABLE``, so this is the
    standard twelve-step table rebuild.  Existing rows are preserved; a row
    that is somehow both uploaded and reserved is normalized to "uploaded"
    (the server has the key; the local reservation is meaningless), so an
    older database can never fail the migration.
    """
    async with db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='prekeys'"
    ) as cursor:
        if await cursor.fetchone() is None:
            return
    async with db.execute("PRAGMA table_info(prekeys)") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}
    if "reserved" not in columns:
        return

    await db.execute(
        "CREATE TABLE prekeys_rebuilt ("
        "prekey_id INTEGER PRIMARY KEY, "
        "private_key BLOB NOT NULL, "
        "public_key BLOB NOT NULL, "
        "uploaded INTEGER NOT NULL DEFAULT 0 CHECK (uploaded IN (0, 1)), "
        "reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved IN (0, 1)), "
        "created_at INTEGER NOT NULL, "
        "CHECK (NOT (uploaded = 1 AND reserved = 1))"
        ")"
    )
    await db.execute(
        "INSERT INTO prekeys_rebuilt "
        "(prekey_id, private_key, public_key, uploaded, reserved, created_at) "
        "SELECT prekey_id, private_key, public_key, uploaded, "
        "CASE WHEN uploaded = 1 THEN 0 ELSE reserved END, created_at FROM prekeys"
    )
    await db.execute("DROP TABLE prekeys")
    await db.execute("ALTER TABLE prekeys_rebuilt RENAME TO prekeys")


async def _add_prekey_generation_column(db: aiosqlite.Connection) -> None:
    """Add ``prekeys.generation_id`` so keys can be aged as a batch.

    ``MAWPreKeysCleaner`` expires whole *generations* (a batch of keys created
    together), keeping the two most recent, so retention needs a generation
    stamp on each key.  Existing rows get ``0`` — a legacy generation that is
    never expired by the cleanup, which is the safe default.
    """
    async with db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='prekeys'"
    ) as cursor:
        if await cursor.fetchone() is None:
            return
    async with db.execute("PRAGMA table_info(prekeys)") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}
    if "generation_id" in columns:
        return
    await db.execute(
        "ALTER TABLE prekeys ADD COLUMN generation_id INTEGER NOT NULL DEFAULT 0"
    )


# (target version, SQL statements) — applied in order, each in one transaction.
MIGRATIONS: tuple[tuple[int, tuple[MigrationStep, ...]], ...] = (
    (
        1,
        (
            """
            CREATE TABLE device (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                registration_id INTEGER NOT NULL,
                identity_private_key BLOB NOT NULL,
                identity_public_key BLOB NOT NULL,
                signed_prekey_id INTEGER NOT NULL,
                signed_prekey_private_key BLOB NOT NULL,
                signed_prekey_public_key BLOB NOT NULL,
                signed_prekey_signature BLOB NOT NULL,
                signed_prekey_created_at INTEGER NOT NULL,
                next_prekey_id INTEGER NOT NULL,
                device_id INTEGER NOT NULL DEFAULT 1,
                metadata TEXT NOT NULL DEFAULT '{}',
                updated_at INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE prekeys (
                prekey_id INTEGER PRIMARY KEY,
                private_key BLOB NOT NULL,
                public_key BLOB NOT NULL,
                uploaded INTEGER NOT NULL DEFAULT 0 CHECK (uploaded IN (0, 1)),
                created_at INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE signed_prekeys (
                signed_prekey_id INTEGER PRIMARY KEY,
                private_key BLOB NOT NULL,
                public_key BLOB NOT NULL,
                signature BLOB NOT NULL,
                created_at INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE sessions (
                address TEXT PRIMARY KEY,
                record TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE identities (
                address TEXT PRIMARY KEY,
                identity_key BLOB NOT NULL,
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE recipient_devices (
                owner TEXT NOT NULL,
                device_id INTEGER NOT NULL,
                info TEXT NOT NULL DEFAULT '{}',
                refreshed_at INTEGER NOT NULL,
                PRIMARY KEY (owner, device_id)
            )
            """,
        ),
    ),
    (
        2,
        (
            "ALTER TABLE device ADD COLUMN noise_private_key BLOB",
            "ALTER TABLE device ADD COLUMN noise_public_key BLOB",
        ),
    ),
    (
        3,
        (
            # Local reservation state is separate from server acceptance.
            # A reserved key is claimed by one local operation only; it is
            # NOT uploaded until the server accepts an upload batch.
            _add_prekey_reserved_column,
        ),
    ),
    (
        4,
        (
            # "uploaded" and "reserved" are mutually exclusive; enforce it in
            # the database as well as in the record and store layers.
            _enforce_prekey_state_check,
        ),
    ),
    (
        5,
        (
            # Prekey generations: a batch of keys created together.  Retention
            # expires whole generations (MAWPreKeysCleaner), which needs the
            # stamp on each key.
            _add_prekey_generation_column,
            "CREATE TABLE IF NOT EXISTS prekey_generations ("
            "generation_id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "created_at INTEGER NOT NULL)",
        ),
    ),
)


async def load_schema_version(db: aiosqlite.Connection) -> int | None:
    """Read the schema version; None when the table does not exist yet."""
    try:
        async with db.execute("SELECT MAX(version) FROM schema_version") as cursor:
            row = await cursor.fetchone()
    except aiosqlite.OperationalError:
        return None
    if row is None or row[0] is None:
        return None
    return int(row[0])


async def apply_migrations(db: aiosqlite.Connection) -> int:
    """Bring an opened database up to :data:`SCHEMA_VERSION`.

    Raises :class:`SchemaTooNewError` when the stored version is newer than
    this implementation understands.  Returns the resulting version.
    """
    current = await load_schema_version(db)
    if current is not None and current > SCHEMA_VERSION:
        raise SchemaTooNewError(
            f"database schema version {current} is newer than supported "
            f"version {SCHEMA_VERSION}"
        )

    from_version = current if current is not None else 0
    for target, statements in MIGRATIONS:
        if target <= from_version:
            continue
        await db.execute("BEGIN IMMEDIATE")
        try:
            for statement in statements:
                if callable(statement):
                    await statement(db)
                else:
                    await db.execute(statement)
            await db.execute(
                "CREATE TABLE IF NOT EXISTS schema_version ("
                "version INTEGER NOT NULL, applied_at INTEGER NOT NULL)"
            )
            await db.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                (target, 0),
            )
            await db.execute(f"PRAGMA user_version = {target}")
            await db.execute("COMMIT")
        except BaseException:
            await db.execute("ROLLBACK")
            raise
    return SCHEMA_VERSION


__all__ = ["MIGRATIONS", "SCHEMA_VERSION", "apply_migrations", "load_schema_version"]
