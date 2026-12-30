"""Pure-Python Signal 1:1 primitives (P1).

An offline, dependency-light implementation of the exact Signal Protocol code
path that the Messenger/WhatsApp 1:1 E2EE uses (protobuf serializer, session
v3), validated bit-for-bit against the deterministic P0 vector suite in
``experiments/signal-vectors/``.

Layers:

- :mod:`.curve`    X25519, clamping, XEdDSA sign/verify
- :mod:`.kdf`      HKDF-SHA256 with the exact protocol info strings
- :mod:`.cipher`   AES-256-CBC + PKCS#7 (Signal's CBC semantics)
- :mod:`.keys`     identity/prekey/bundle key types
- :mod:`.ratchet`  root/chain/message keys and the double-ratchet machine
- :mod:`.protocol` SignalMessage / PreKeySignalMessage wire codecs
- :mod:`.record`   in-memory session state and records
- :mod:`.session`  in-memory stores, SessionBuilder, SessionCipher

No asyncio, no networking, no Messenger types, no global mutable state.  All
randomness flows through an injectable provider (``rng(n: int) -> bytes``)
so tests can reproduce sessions deterministically.
"""

from . import cipher, curve, kdf, keys, protocol, ratchet, record, session
from .curve import KeyPair, RandomProvider, agree, clamp, sign, verify
from .errors import (
    InvalidMacError,
    InvalidSignatureError,
    OldCounterError,
    SignalError,
    TooFarIntoFutureError,
    UntrustedIdentityError,
)
from .keys import (
    IdentityKey,
    IdentityKeyPair,
    PreKeyBundle,
    PreKeyRecord,
    SignedPreKeyRecord,
    generate_signed_pre_key,
)
from .protocol import (
    CURRENT_VERSION,
    PREKEY_TYPE,
    WHISPER_TYPE,
    PreKeySignalMessage,
    SignalAddress,
    SignalMessage,
)
from .ratchet import ChainKey, MessageKeys, RootKey
from .record import SessionRecord, SessionState
from .session import (
    InMemoryIdentityKeyStore,
    InMemoryPreKeyStore,
    InMemorySessionStore,
    InMemorySignedPreKeyStore,
    SessionBuilder,
    SessionCipher,
)

__version__ = "0.1.0"

__all__ = [
    "CURRENT_VERSION",
    "PREKEY_TYPE",
    "WHISPER_TYPE",
    "ChainKey",
    "IdentityKey",
    "IdentityKeyPair",
    "InMemoryIdentityKeyStore",
    "InMemoryPreKeyStore",
    "InMemorySessionStore",
    "InMemorySignedPreKeyStore",
    "InvalidMacError",
    "InvalidSignatureError",
    "KeyPair",
    "MessageKeys",
    "OldCounterError",
    "PreKeyBundle",
    "PreKeyRecord",
    "PreKeySignalMessage",
    "RandomProvider",
    "RootKey",
    "SessionBuilder",
    "SessionCipher",
    "SessionRecord",
    "SessionState",
    "SignalAddress",
    "SignalError",
    "SignalMessage",
    "SignedPreKeyRecord",
    "TooFarIntoFutureError",
    "UntrustedIdentityError",
    "agree",
    "cipher",
    "clamp",
    "curve",
    "generate_signed_pre_key",
    "kdf",
    "keys",
    "protocol",
    "ratchet",
    "record",
    "session",
    "sign",
    "verify",
]
