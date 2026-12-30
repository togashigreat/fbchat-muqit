"""Durable E2EE state storage for the Signal layer.

The KeyStore protocol is the boundary: the Signal implementation
(:mod:`fbchat_muqit.e2ee.signal`) never touches databases, files, or asyncio;
everything durable crosses this interface as value records
(:mod:`.records`).  Implementations:

- :class:`.memory_store.MemoryKeyStore` — in-memory (tests);
- :class:`.sqlite_store.SQLiteKeyStore` — async SQLite (aiosqlite).
"""

from .keystore import (
    DeviceLoader,
    DuplicatePreKeyError,
    KeyStore,
    KeyStoreError,
    KeyStoreRuntimeError,
    NoDeviceError,
    SchemaTooNewError,
)
from .memory_store import MemoryKeyStore
from .records import (
    MAX_PREKEY_ID,
    DeviceInfo,
    DeviceRecord,
    IdentitySaveResult,
    IdentitySaveStatus,
    OneTimePreKey,
    SignedPreKey,
    StoredIdentity,
)
from .sqlite_store import SQLiteKeyStore

__all__ = [
    "DeviceInfo",
    "DeviceLoader",
    "DeviceRecord",
    "DuplicatePreKeyError",
    "IdentitySaveResult",
    "IdentitySaveStatus",
    "KeyStore",
    "KeyStoreError",
    "KeyStoreRuntimeError",
    "MAX_PREKEY_ID",
    "MemoryKeyStore",
    "NoDeviceError",
    "OneTimePreKey",
    "SQLiteKeyStore",
    "SchemaTooNewError",
    "SignedPreKey",
    "StoredIdentity",
]
