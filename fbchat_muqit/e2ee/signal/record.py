"""In-memory session state and record.

Pure value containers — no filesystem I/O.  Persistence is a later KeyStore
phase; ``to_structure`` / ``from_structure`` provide JSON-safe snapshots
(hex-encoded byte fields) so a store can serialize them however it wants.

Structure of a session record:

- one **current** session state plus archived previous states (max 40);
- each state holds identity/registration ids, the root key, one sender chain
  (with a private ratchet key pair), up to 5 receiver chains (public ratchet
  key + chain key + cached skipped message keys), a sender base key, and an
  optional unacknowledged pre-key message.
"""

from __future__ import annotations

from .curve import KeyPair
from .errors import InvalidKeyError
from .ratchet import ChainKey, MessageKeys

ARCHIVED_STATES_MAX_LENGTH = 40
MAX_MESSAGE_KEYS = 2000
MAX_RECEIVER_CHAINS = 5

_LAST_RESORT_PREKEY_ID = 0xFFFFFF  # util/medium MaxValue


def _hex(data: bytes | None) -> str | None:
    return None if data is None else data.hex()


def _unhex(data: str | None) -> bytes | None:
    return None if data is None else bytes.fromhex(data)


class PendingPreKey:
    """An unacknowledged prekey message."""

    __slots__ = ("prekey_id", "signed_prekey_id", "base_key")

    def __init__(
        self, prekey_id: int | None, signed_prekey_id: int, base_key: bytes
    ) -> None:
        self.prekey_id = prekey_id  # None means "no one-time prekey used"
        self.signed_prekey_id = signed_prekey_id
        self.base_key = base_key  # serialized 33 bytes

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, PendingPreKey)
            and self.prekey_id == other.prekey_id
            and self.signed_prekey_id == other.signed_prekey_id
            and self.base_key == other.base_key
        )


class ReceiverChain:
    """A receiving chain keyed by the sender's ratchet key."""

    __slots__ = ("sender_ratchet_key", "chain_key", "message_keys")

    def __init__(
        self, sender_ratchet_key: bytes, chain_key: ChainKey
    ) -> None:
        self.sender_ratchet_key = sender_ratchet_key  # serialized 33 bytes
        self.chain_key = chain_key
        self.message_keys: list[MessageKeys] = []

    def add_message_keys(self, keys: MessageKeys) -> None:
        self.message_keys.append(keys)
        if len(self.message_keys) > MAX_MESSAGE_KEYS:
            self.message_keys.pop(0)

    def remove_message_keys(self, index: int) -> MessageKeys | None:
        for i, keys in enumerate(self.message_keys):
            if keys.index == index:
                return self.message_keys.pop(i)
        return None

    def has_message_keys(self, index: int) -> bool:
        return any(keys.index == index for keys in self.message_keys)


class SenderChain:
    """Our sending chain: private ratchet key pair + current chain key."""

    __slots__ = ("ratchet_key_pair", "chain_key")

    def __init__(self, ratchet_key_pair: KeyPair, chain_key: ChainKey) -> None:
        self.ratchet_key_pair = ratchet_key_pair
        self.chain_key = chain_key


class SessionState:
    """One version-3 session state."""

    __slots__ = (
        "session_version",
        "local_identity",
        "remote_identity",
        "local_registration_id",
        "remote_registration_id",
        "previous_counter",
        "root_key",
        "sender_base_key",
        "sender_chain",
        "receiver_chains",
        "pending_pre_key",
    )

    def __init__(self) -> None:
        self.session_version: int = 0
        self.local_identity: bytes | None = None  # serialized 33 bytes
        self.remote_identity: bytes | None = None  # serialized 33 bytes
        self.local_registration_id: int = 0
        self.remote_registration_id: int = 0
        self.previous_counter: int = 0
        self.root_key: bytes | None = None
        self.sender_base_key: bytes | None = None  # serialized 33 bytes
        self.sender_chain: SenderChain | None = None
        self.receiver_chains: list[ReceiverChain] = []
        self.pending_pre_key: PendingPreKey | None = None

    # Simple fields (session_version, local_identity, remote_identity,
    # local_registration_id, remote_registration_id, previous_counter,
    # root_key, sender_base_key) are accessed directly as attributes.

    # -- chains --------------------------------------------------------------

    def has_sender_chain(self) -> bool:
        return self.sender_chain is not None

    def sender_ratchet_key(self) -> bytes:
        """Serialized public ratchet key of the current sending chain."""
        return self.sender_chain.ratchet_key_pair.serialized_public()  # type: ignore[union-attr]

    def sender_ratchet_key_pair(self) -> KeyPair:
        if self.sender_chain is None:
            raise InvalidKeyError("session state has no sender chain")
        return self.sender_chain.ratchet_key_pair

    def sender_chain_key(self) -> ChainKey:
        if self.sender_chain is None:
            raise InvalidKeyError("session state has no sender chain")
        return self.sender_chain.chain_key

    def set_sender_chain(self, ratchet_key_pair: KeyPair, chain_key: ChainKey) -> None:
        self.sender_chain = SenderChain(ratchet_key_pair, chain_key)

    def set_sender_chain_key(self, chain_key: ChainKey) -> None:
        if self.sender_chain is None:
            raise InvalidKeyError("session state has no sender chain")
        self.sender_chain.chain_key = chain_key

    def _receiver_chain(self, sender_ratchet_key: bytes) -> ReceiverChain | None:
        for chain in self.receiver_chains:
            if chain.sender_ratchet_key == sender_ratchet_key:
                return chain
        return None

    def has_receiver_chain(self, sender_ratchet_key: bytes) -> bool:
        return self._receiver_chain(sender_ratchet_key) is not None

    def receiver_chain_key(self, sender_ratchet_key: bytes) -> ChainKey | None:
        chain = self._receiver_chain(sender_ratchet_key)
        return None if chain is None else chain.chain_key

    def add_receiver_chain(self, sender_ratchet_key: bytes, chain_key: ChainKey) -> None:
        self.receiver_chains.append(ReceiverChain(sender_ratchet_key, chain_key))
        if len(self.receiver_chains) > MAX_RECEIVER_CHAINS:
            self.receiver_chains.pop(0)

    def set_receiver_chain_key(self, sender_ratchet_key: bytes, chain_key: ChainKey) -> None:
        chain = self._receiver_chain(sender_ratchet_key)
        if chain is not None:
            chain.chain_key = chain_key

    # -- skipped message keys -------------------------------------------------

    def has_message_keys(self, sender_ratchet_key: bytes, counter: int) -> bool:
        chain = self._receiver_chain(sender_ratchet_key)
        return chain is not None and chain.has_message_keys(counter)

    def set_message_keys(self, sender_ratchet_key: bytes, keys: MessageKeys) -> None:
        chain = self._receiver_chain(sender_ratchet_key)
        if chain is not None:
            chain.add_message_keys(keys)

    def remove_message_keys(self, sender_ratchet_key: bytes, counter: int) -> MessageKeys:
        chain = self._receiver_chain(sender_ratchet_key)
        if chain is None:
            raise InvalidKeyError("no receiver chain for the given ratchet key")
        keys = chain.remove_message_keys(counter)
        if keys is None:
            raise InvalidKeyError("no cached message keys for the given counter")
        return keys

    # -- unacknowledged prekey message ----------------------------------------

    def has_unacknowledged_prekey_message(self) -> bool:
        return self.pending_pre_key is not None

    def set_unacknowledged_prekey_message(
        self, prekey_id: int | None, signed_prekey_id: int, base_key: bytes
    ) -> None:
        self.pending_pre_key = PendingPreKey(prekey_id, signed_prekey_id, base_key)

    def unacknowledged_prekey_message(self) -> PendingPreKey | None:
        return self.pending_pre_key

    def clear_unacknowledged_prekey_message(self) -> None:
        self.pending_pre_key = None

    # -- serialization ---------------------------------------------------------

    def to_structure(self) -> dict:
        """JSON-safe snapshot (hex-encoded byte fields)."""
        receiver_chains = [
            {
                "sender_ratchet_key_hex": _hex(chain.sender_ratchet_key),
                "chain_key_hex": _hex(chain.chain_key.key),
                "chain_key_index": chain.chain_key.index,
                "message_keys": [
                    {
                        "cipher_key_hex": _hex(keys.cipher_key),
                        "mac_key_hex": _hex(keys.mac_key),
                        "iv_hex": _hex(keys.iv),
                        "index": keys.index,
                    }
                    for keys in chain.message_keys
                ],
            }
            for chain in self.receiver_chains
        ]
        sender_chain = None
        if self.sender_chain is not None:
            sender_chain = {
                "ratchet_private_key_hex": _hex(self.sender_chain.ratchet_key_pair.private_key),
                "ratchet_public_key_hex": _hex(self.sender_chain.ratchet_key_pair.public_key),
                "chain_key_hex": _hex(self.sender_chain.chain_key.key),
                "chain_key_index": self.sender_chain.chain_key.index,
            }
        pending = None
        if self.pending_pre_key is not None:
            pending = {
                "prekey_id": self.pending_pre_key.prekey_id,
                "signed_prekey_id": self.pending_pre_key.signed_prekey_id,
                "base_key_hex": _hex(self.pending_pre_key.base_key),
            }
        return {
            "session_version": self.session_version,
            "local_identity_hex": _hex(self.local_identity),
            "remote_identity_hex": _hex(self.remote_identity),
            "local_registration_id": self.local_registration_id,
            "remote_registration_id": self.remote_registration_id,
            "previous_counter": self.previous_counter,
            "root_key_hex": _hex(self.root_key),
            "sender_base_key_hex": _hex(self.sender_base_key),
            "sender_chain": sender_chain,
            "receiver_chains": receiver_chains,
            "pending_pre_key": pending,
        }

    @classmethod
    def from_structure(cls, structure: dict) -> "SessionState":
        state = cls()
        state.session_version = structure["session_version"]
        state.local_identity = _unhex(structure["local_identity_hex"])
        state.remote_identity = _unhex(structure["remote_identity_hex"])
        state.local_registration_id = structure["local_registration_id"]
        state.remote_registration_id = structure["remote_registration_id"]
        state.previous_counter = structure["previous_counter"]
        state.root_key = _unhex(structure["root_key_hex"])
        state.sender_base_key = _unhex(structure["sender_base_key_hex"])
        if (sc := structure["sender_chain"]) is not None:
            state.set_sender_chain(
                KeyPair(_unhex(sc["ratchet_private_key_hex"]), _unhex(sc["ratchet_public_key_hex"])),
                ChainKey(_unhex(sc["chain_key_hex"]), sc["chain_key_index"]),
            )
        for rc in structure["receiver_chains"]:
            chain = ReceiverChain(
                _unhex(rc["sender_ratchet_key_hex"]),
                ChainKey(_unhex(rc["chain_key_hex"]), rc["chain_key_index"]),
            )
            for mk in rc["message_keys"]:
                chain.message_keys.append(
                    MessageKeys(_unhex(mk["cipher_key_hex"]), _unhex(mk["mac_key_hex"]), _unhex(mk["iv_hex"]), mk["index"])
                )
            state.receiver_chains.append(chain)
        if (pp := structure["pending_pre_key"]) is not None:
            state.pending_pre_key = PendingPreKey(
                pp["prekey_id"], pp["signed_prekey_id"], _unhex(pp["base_key_hex"])
            )
        return state


class SessionRecord:
    """Current state + archived previous states."""

    __slots__ = ("session_state", "previous_states", "fresh")

    def __init__(self) -> None:
        self.session_state = SessionState()
        self.previous_states: list[SessionState] = []
        self.fresh = True

    def is_fresh(self) -> bool:
        return self.fresh

    def previous_session_states(self) -> list[SessionState]:
        return list(self.previous_states)

    def set_state(self, state: SessionState) -> None:
        self.session_state = state
        self.fresh = False

    def has_session_state(self, version: int, sender_base_key: bytes) -> bool:
        if (
            self.session_state.session_version == version
            and self.session_state.sender_base_key == sender_base_key
        ):
            return True
        return any(
            state.session_version == version and state.sender_base_key == sender_base_key
            for state in self.previous_states
        )

    def archive_current_state(self) -> None:
        self.promote_state(SessionState())

    def promote_state(self, promoted_state: SessionState) -> None:
        self.previous_states.insert(0, self.session_state)
        self.session_state = promoted_state
        if len(self.previous_states) > ARCHIVED_STATES_MAX_LENGTH:
            self.previous_states.pop()

    def to_structure(self) -> dict:
        return {
            "session_state": self.session_state.to_structure(),
            "previous_states": [state.to_structure() for state in self.previous_states],
        }

    @classmethod
    def from_structure(cls, structure: dict) -> "SessionRecord":
        record = cls()
        record.session_state = SessionState.from_structure(structure["session_state"])
        record.previous_states = [
            SessionState.from_structure(s) for s in structure["previous_states"]
        ]
        record.fresh = False
        return record


__all__ = [
    "ARCHIVED_STATES_MAX_LENGTH",
    "MAX_MESSAGE_KEYS",
    "MAX_RECEIVER_CHAINS",
    "PendingPreKey",
    "ReceiverChain",
    "SenderChain",
    "SessionRecord",
    "SessionState",
    "_LAST_RESORT_PREKEY_ID",
]
