"""Root/chain/message keys and the double-ratchet state machine.

Value objects for the root, chain and message keys.  The two
``get_or_create_*`` functions implement the receiver-side state machine:

- symmetric ratchet: every message derives its keys from the chain key, then
  the chain key ratchets forward (HMAC seeds 0x01 / 0x02);
- DH ratchet: an unknown sender ratchet key derives a new receiver chain from
  the root key, generates a fresh sending ephemeral, and records
  ``previous_counter`` = ``max(sender index - 1, 0)`` computed with **uint32
  wraparound** (index 0 wraps to 4294967295 — pinned by vector
  C-session-state-after-receive);
- skipped message keys are cached per receiver chain, at most
  :data:`MAX_SKIP` ahead (ErrTooFarIntoFuture) and at most
  ``record.MAX_MESSAGE_KEYS`` per chain; a replayed counter raises
  :class:`~fbchat_muqit.e2ee.signal.errors.OldCounterError`.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import TYPE_CHECKING

from . import curve, kdf
from .errors import OldCounterError, TooFarIntoFutureError

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids an import cycle
    from .curve import KeyPair
    from .record import SessionState

MAX_SKIP = 2000  # the reference's maxFutureMessages cap

_MESSAGE_KEY_SEED = b"\x01"
_CHAIN_KEY_SEED = b"\x02"


class MessageKeys:
    """Symmetric keys for a single message."""

    __slots__ = ("cipher_key", "mac_key", "iv", "index")

    def __init__(self, cipher_key: bytes, mac_key: bytes, iv: bytes, index: int) -> None:
        self.cipher_key = cipher_key
        self.mac_key = mac_key
        self.iv = iv
        self.index = index

    def __repr__(self) -> str:  # pragma: no cover - must never leak keys
        return f"MessageKeys(index={self.index})"


class ChainKey:
    """A sending or receiving chain key with its position."""

    __slots__ = ("key", "index")

    def __init__(self, key: bytes, index: int) -> None:
        self.key = key
        self.index = index

    def next_key(self) -> "ChainKey":
        """HMAC-SHA256(chain, 0x02) — raw next chain key, no HKDF."""
        return ChainKey(self._base_material(_CHAIN_KEY_SEED), self.index + 1)

    def message_keys(self) -> MessageKeys:
        """HMAC-SHA256(chain, 0x01) -> HKDF 'WhisperMessageKeys' -> 32/32/16."""
        base = self._base_material(_MESSAGE_KEY_SEED)
        material = kdf.derive_secrets(
            base, None, kdf.INFO_WHISPER_MESSAGE_KEYS, kdf.MESSAGE_KEYS_SIZE
        )
        return MessageKeys(material[:32], material[32:64], material[64:80], self.index)

    def _base_material(self, seed: bytes) -> bytes:
        return hmac.new(self.key, seed, hashlib.sha256).digest()

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, ChainKey)
            and self.key == other.key
            and self.index == other.index
        )

    def __hash__(self) -> int:
        return hash((self.key, self.index))

    def __repr__(self) -> str:  # pragma: no cover - must never leak keys
        return f"ChainKey(index={self.index})"


class RootKey:
    """Root key from which chains are derived."""

    __slots__ = ("key",)

    def __init__(self, key: bytes) -> None:
        self.key = key

    def create_chain(
        self, their_ratchet_key: bytes, our_ratchet_key_pair: "KeyPair"
    ) -> tuple["RootKey", ChainKey]:
        """KDF step on the DH of their ratchet key with our private key.

        HKDF-SHA256 info 'WhisperRatchet', salt = current root key, 64 bytes
        split into (new root key, new chain key at index 0).
        """
        shared = curve.agree(our_ratchet_key_pair.private_key, their_ratchet_key)
        material = kdf.derive_secrets(
            shared, self.key, kdf.INFO_WHISPER_RATCHET, kdf.DERIVED_SECRETS_SIZE
        )
        return RootKey(material[:32]), ChainKey(material[32:], 0)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, RootKey) and self.key == other.key

    def __hash__(self) -> int:
        return hash(self.key)

    def __repr__(self) -> str:  # pragma: no cover - must never leak keys
        return "RootKey(<secret>)"


def get_or_create_chain_key(
    state: "SessionState",
    their_ephemeral: bytes,
    rng: curve.RandomProvider = curve.default_rng,
) -> ChainKey:
    """Return the receiver chain key for ``their_ephemeral`` (serialized form),
    performing a DH ratchet step when the chain is unknown.

    Entropy: exactly one 32-byte key pair draw on a new chain, matching
    the reference's chain-key creation.
    """
    existing = state.receiver_chain_key(their_ephemeral)
    if existing is not None:
        return existing

    root = RootKey(state.root_key)
    our_ephemeral = state.sender_ratchet_key_pair()
    their_raw = curve.parse_public(their_ephemeral)

    receiver_root, receiver_chain_key = root.create_chain(their_raw, our_ephemeral)

    our_new_ephemeral = curve.KeyPair.generate(rng)
    sender_root, sender_chain_key = receiver_root.create_chain(
        their_raw, our_new_ephemeral
    )

    state.root_key = sender_root.key
    state.add_receiver_chain(their_ephemeral, receiver_chain_key)
    # uint32 arithmetic: max(index - 1, 0) — index 0 wraps to 2^32-1.
    state.previous_counter = (state.sender_chain_key().index - 1) & 0xFFFFFFFF
    state.set_sender_chain(our_new_ephemeral, sender_chain_key)

    return receiver_chain_key


def get_or_create_message_keys(
    state: "SessionState",
    their_ephemeral: bytes,
    chain_key: ChainKey,
    counter: int,
) -> MessageKeys:
    """Return the message keys for ``counter`` on the given receiver chain.

    Caches skipped keys while advancing; rejects replays and over-long skips.
    No entropy is consumed.
    """
    if chain_key.index > counter:
        if state.has_message_keys(their_ephemeral, counter):
            return state.remove_message_keys(their_ephemeral, counter)
        raise OldCounterError(chain_key.index, counter)

    if counter - chain_key.index > MAX_SKIP:
        raise TooFarIntoFutureError(
            f"message counter is too far into the future: {counter - chain_key.index}"
        )

    while chain_key.index < counter:
        state.set_message_keys(their_ephemeral, chain_key.message_keys())
        chain_key = chain_key.next_key()

    state.set_receiver_chain_key(their_ephemeral, chain_key.next_key())
    return chain_key.message_keys()


__all__ = [
    "MAX_SKIP",
    "ChainKey",
    "MessageKeys",
    "RootKey",
    "get_or_create_chain_key",
    "get_or_create_message_keys",
]
