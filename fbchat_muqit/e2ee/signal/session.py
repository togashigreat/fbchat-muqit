"""Session builder and cipher: X3DH setup plus the encrypt/decrypt flows.

Implements the X3DH session builder (process bundle / process / process v3) and
the session cipher with in-memory stores.  No asyncio, no networking, no global
state: every store instance is explicit, and all randomness flows through an
injectable ``rng`` provider so whole sessions can be driven deterministically in
tests.

Entropy contract (pinned by the P0 vectors):

- ``SessionBuilder.process_bundle``: two 32-byte draws (base key, then sending
  ratchet key);
- ``SessionCipher.decrypt`` / ``decrypt_message``: one 32-byte draw per DH
  ratchet step (unknown sender ratchet key), none otherwise;
- signatures (via :func:`keys.generate_signed_pre_key`): one 64-byte nonce.
"""

from __future__ import annotations

from . import cipher as aes_cipher
from . import curve, kdf, ratchet
from .curve import KeyPair, RandomProvider
from .errors import (
    InvalidSignatureError,
    NoOneTimeKeyError,
    NoSessionError,
    NoSignedPreKeyError,
    NoValidSessionsError,
    OldCounterError,
    OldMessageVersionError,
    SignalError,
    TooFarIntoFutureError,
    UninitializedSessionError,
    UntrustedIdentityError,
    WrongMessageVersionError,
)
from .keys import IdentityKeyPair, PreKeyBundle, PreKeyRecord, SignedPreKeyRecord
from .protocol import (
    CURRENT_VERSION,
    PreKeySignalMessage,
    SignalAddress,
    SignalMessage,
)
from .record import SessionRecord, SessionState

_LAST_RESORT_PREKEY_ID = 0xFFFFFF  # util/medium MaxValue


# --------------------------------------------------------------------------
# in-memory stores
# --------------------------------------------------------------------------


class InMemoryIdentityKeyStore:
    """Identity key pair + trusted remote identities (keys are serialized)."""

    def __init__(self, identity_key_pair: IdentityKeyPair, local_registration_id: int) -> None:
        self._identity_key_pair = identity_key_pair
        self._local_registration_id = local_registration_id
        self._trusted: dict[str, bytes] = {}

    def get_identity_key_pair(self) -> IdentityKeyPair:
        return self._identity_key_pair

    def get_local_registration_id(self) -> int:
        return self._local_registration_id

    def save_identity(self, address: SignalAddress, identity_key: bytes) -> None:
        self._trusted[str(address)] = identity_key

    def is_trusted_identity(self, address: SignalAddress, identity_key: bytes) -> bool:
        trusted = self._trusted.get(str(address))
        return trusted is None or trusted == identity_key


class InMemoryPreKeyStore:
    def __init__(self) -> None:
        self._prekeys: dict[int, PreKeyRecord] = {}

    def store_pre_key(self, prekey_id: int, record: PreKeyRecord) -> None:
        self._prekeys[prekey_id] = record

    def load_pre_key(self, prekey_id: int) -> PreKeyRecord | None:
        return self._prekeys.get(prekey_id)

    def contains_pre_key(self, prekey_id: int) -> bool:
        return prekey_id in self._prekeys

    def remove_pre_key(self, prekey_id: int) -> None:
        self._prekeys.pop(prekey_id, None)


class InMemorySignedPreKeyStore:
    def __init__(self) -> None:
        self._signed_prekeys: dict[int, SignedPreKeyRecord] = {}

    def store_signed_pre_key(
        self, signed_prekey_id: int, record: SignedPreKeyRecord
    ) -> None:
        self._signed_prekeys[signed_prekey_id] = record

    def load_signed_pre_key(self, signed_prekey_id: int) -> SignedPreKeyRecord | None:
        return self._signed_prekeys.get(signed_prekey_id)

    def contains_signed_pre_key(self, signed_prekey_id: int) -> bool:
        return signed_prekey_id in self._signed_prekeys

    def remove_signed_pre_key(self, signed_prekey_id: int) -> None:
        self._signed_prekeys.pop(signed_prekey_id, None)


class InMemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionRecord] = {}

    def load_session(self, address: SignalAddress) -> SessionRecord:
        record = self._sessions.get(str(address))
        if record is None:
            record = SessionRecord()
            self._sessions[str(address)] = record
        return record

    def store_session(self, address: SignalAddress, record: SessionRecord) -> None:
        self._sessions[str(address)] = record

    def contains_session(self, address: SignalAddress) -> bool:
        return str(address) in self._sessions

    def delete_session(self, address: SignalAddress) -> None:
        self._sessions.pop(str(address), None)


# --------------------------------------------------------------------------
# builder
# --------------------------------------------------------------------------


class SessionBuilder:
    """Builds sessions from a PreKeyBundle (initiator) or PreKeySignalMessage
    (responder)."""

    def __init__(
        self,
        session_store: InMemorySessionStore,
        pre_key_store: InMemoryPreKeyStore,
        signed_pre_key_store: InMemorySignedPreKeyStore,
        identity_store: InMemoryIdentityKeyStore,
        remote_address: SignalAddress,
    ) -> None:
        self.session_store = session_store
        self.pre_key_store = pre_key_store
        self.signed_pre_key_store = signed_pre_key_store
        self.identity_store = identity_store
        self.remote_address = remote_address

    # -- initiator side ------------------------------------------------------

    def process_bundle(
        self, bundle: PreKeyBundle, rng: RandomProvider = curve.default_rng
    ) -> None:
        """Build a session from a published PreKeyBundle (ProcessBundle).

        Entropy: base key (32 bytes), then sending ratchet key (32 bytes).
        """
        if not self.identity_store.is_trusted_identity(self.remote_address, bundle.identity_key):
            raise UntrustedIdentityError("identity key is not trusted")
        if bundle.signed_prekey_public is None:
            raise NoSignedPreKeyError(bundle.signed_prekey_id)

        # Signature by the identity key over the 0x05-prefixed SPK form.
        if not curve.verify(
            curve.parse_public(bundle.identity_key),
            bundle.signed_prekey_public,
            bundle.signed_prekey_signature,
        ):
            raise InvalidSignatureError("prekey bundle signature verification failed")

        session_record = self.session_store.load_session(self.remote_address)

        our_base_key = KeyPair.generate(rng)
        their_identity = bundle.identity_key
        their_signed_prekey = bundle.signed_prekey_public

        # X3DH master secret: 32x0xFF discontinuity + dh1..dh4.
        our_identity_pair = self.identity_store.get_identity_key_pair()
        master_secret = bytearray(b"\xff" * 32)
        master_secret += curve.agree(
            our_identity_pair.private_key, curve.parse_public(their_signed_prekey)
        )
        master_secret += curve.agree(our_base_key.private_key, curve.parse_public(their_identity))
        master_secret += curve.agree(our_base_key.private_key, curve.parse_public(their_signed_prekey))
        if bundle.prekey_public is not None:
            master_secret += curve.agree(
                our_base_key.private_key, curve.parse_public(bundle.prekey_public)
            )

        derived = kdf.derive_secrets(
            bytes(master_secret), None, kdf.INFO_WHISPER_TEXT, kdf.DERIVED_SECRETS_SIZE
        )
        initial_root = ratchet.RootKey(derived[:32])
        initial_chain = ratchet.ChainKey(derived[32:], 0)

        # First sending ratchet step over their signed prekey.
        sending_ratchet_key = KeyPair.generate(rng)
        sending_root, sending_chain = initial_root.create_chain(
            curve.parse_public(their_signed_prekey), sending_ratchet_key
        )

        state = session_record.session_state
        state.session_version = CURRENT_VERSION
        state.remote_identity = their_identity
        state.local_identity = our_identity_pair.public_key.serialize()
        state.add_receiver_chain(their_signed_prekey, initial_chain)
        state.set_sender_chain(sending_ratchet_key, sending_chain)
        state.root_key = sending_root.key
        state.set_unacknowledged_prekey_message(
            bundle.prekey_id, bundle.signed_prekey_id, our_base_key.serialized_public()
        )
        state.local_registration_id = self.identity_store.get_local_registration_id()
        state.remote_registration_id = bundle.registration_id
        state.sender_base_key = our_base_key.serialized_public()

        self.session_store.store_session(self.remote_address, session_record)
        self.identity_store.save_identity(self.remote_address, their_identity)

    # -- responder side ------------------------------------------------------

    def process(
        self,
        session_record: SessionRecord,
        message: PreKeySignalMessage,
    ) -> int | None:
        """Build the responder session from an incoming PreKeySignalMessage
        (Builder.Process + processV3).  Consumes no entropy; returns the
        one-time prekey id to remove, or None.
        """
        their_identity = message.identity_key
        if not self.identity_store.is_trusted_identity(self.remote_address, their_identity):
            raise UntrustedIdentityError("identity key is not trusted")

        unsigned_prekey_id = self._process_v3(session_record, message)
        self.identity_store.save_identity(self.remote_address, their_identity)
        return unsigned_prekey_id

    def _process_v3(
        self, session_record: SessionRecord, message: PreKeySignalMessage
    ) -> int | None:
        if session_record.has_session_state(message.message_version(), message.base_key):
            # Already processed this prekey message; let the inner message
            # fall through to the normal decrypt path.
            return None

        signed_prekey_record = self.signed_pre_key_store.load_signed_pre_key(
            message.signed_pre_key_id
        )
        if signed_prekey_record is None:
            raise NoSignedPreKeyError(message.signed_pre_key_id)
        our_signed_prekey = signed_prekey_record.key_pair()

        our_one_time = None
        if message.pre_key_id is not None:
            one_time_record = self.pre_key_store.load_pre_key(message.pre_key_id)
            if one_time_record is None:
                raise NoOneTimeKeyError(message.pre_key_id)
            our_one_time = one_time_record.key_pair()

        if not session_record.is_fresh():
            session_record.archive_current_state()

        state = session_record.session_state
        our_identity_pair = self.identity_store.get_identity_key_pair()
        their_base = curve.parse_public(message.base_key)
        their_identity = curve.parse_public(message.identity_key)

        master_secret = bytearray(b"\xff" * 32)
        master_secret += curve.agree(our_signed_prekey.private_key, their_identity)
        master_secret += curve.agree(our_identity_pair.private_key, their_base)
        master_secret += curve.agree(our_signed_prekey.private_key, their_base)
        if our_one_time is not None:
            master_secret += curve.agree(our_one_time.private_key, their_base)

        derived = kdf.derive_secrets(
            bytes(master_secret), None, kdf.INFO_WHISPER_TEXT, kdf.DERIVED_SECRETS_SIZE
        )
        root = ratchet.RootKey(derived[:32])
        chain = ratchet.ChainKey(derived[32:], 0)

        state.session_version = CURRENT_VERSION
        state.remote_identity = message.identity_key
        state.local_identity = our_identity_pair.public_key.serialize()
        # The responder's first sending chain uses its signed prekey as the
        # ratchet key.
        state.set_sender_chain(our_signed_prekey, chain)
        state.root_key = root.key
        state.local_registration_id = self.identity_store.get_local_registration_id()
        state.remote_registration_id = message.registration_id
        state.sender_base_key = message.base_key

        if message.pre_key_id is not None and message.pre_key_id != _LAST_RESORT_PREKEY_ID:
            return message.pre_key_id
        return None


# --------------------------------------------------------------------------
# cipher
# --------------------------------------------------------------------------


class SessionCipher:
    """Encrypt/decrypt entry point for an established (or establishing)
    session."""

    def __init__(self, builder: SessionBuilder, remote_address: SignalAddress) -> None:
        self.session_store = builder.session_store
        self.pre_key_store = builder.pre_key_store
        self.identity_store = builder.identity_store
        self.remote_address = remote_address
        self.builder = builder

    # -- encrypt ---------------------------------------------------------------

    def encrypt(
        self, plaintext: bytes, rng: RandomProvider = curve.default_rng
    ) -> SignalMessage | PreKeySignalMessage:
        """Encrypt under the current sending chain.  Consumes no entropy
        (``rng`` is accepted for interface symmetry and unused)."""
        del rng  # encrypting never draws randomness
        session_record = self.session_store.load_session(self.remote_address)
        state = session_record.session_state
        chain_key = state.sender_chain_key()
        message_keys = chain_key.message_keys()

        body = aes_cipher.encrypt(
            message_keys.cipher_key, message_keys.iv, plaintext
        )
        message = SignalMessage.create(
            state.session_version,
            chain_key.index,
            state.previous_counter,
            message_keys.mac_key,
            state.sender_ratchet_key(),
            body,
            state.local_identity,
            state.remote_identity,
        )

        result: SignalMessage | PreKeySignalMessage = message
        if state.has_unacknowledged_prekey_message():
            pending = state.unacknowledged_prekey_message()
            result = PreKeySignalMessage.create(
                state.session_version,
                state.local_registration_id,
                pending.prekey_id,  # type: ignore[union-attr]
                pending.signed_prekey_id,  # type: ignore[union-attr]
                pending.base_key,  # type: ignore[union-attr]
                state.local_identity,
                message,
            )

        state.set_sender_chain_key(chain_key.next_key())
        if not self.identity_store.is_trusted_identity(
            self.remote_address, state.remote_identity
        ):
            raise UntrustedIdentityError("identity key is not trusted")
        self.identity_store.save_identity(self.remote_address, state.remote_identity)
        self.session_store.store_session(self.remote_address, session_record)
        return result

    # -- decrypt -----------------------------------------------------------------

    def decrypt(
        self, message: SignalMessage, rng: RandomProvider = curve.default_rng
    ) -> bytes:
        """Decrypt a plain SignalMessage with the stored session."""
        if not self.session_store.contains_session(self.remote_address):
            raise NoSessionError(f"no session for {self.remote_address}")
        session_record = self.session_store.load_session(self.remote_address)
        plaintext = self._decrypt_with_record(session_record, message, rng)
        if not self.identity_store.is_trusted_identity(
            self.remote_address, session_record.session_state.remote_identity
        ):
            raise UntrustedIdentityError("identity key is not trusted")
        self.session_store.store_session(self.remote_address, session_record)
        return plaintext

    def decrypt_message(
        self, message: PreKeySignalMessage, rng: RandomProvider = curve.default_rng
    ) -> bytes:
        """Decrypt an incoming PreKeySignalMessage, building the session if
        needed (DecryptMessageReturnKey)."""
        session_record = self.session_store.load_session(self.remote_address)
        unsigned_prekey_id = self.builder.process(session_record, message)
        plaintext = self._decrypt_with_record(
            session_record, message.whisper_message(), rng
        )
        self.session_store.store_session(self.remote_address, session_record)
        if unsigned_prekey_id is not None:
            self.pre_key_store.remove_pre_key(unsigned_prekey_id)
        return plaintext

    def _decrypt_with_record(
        self,
        session_record: SessionRecord,
        message: SignalMessage,
        rng: RandomProvider,
    ) -> bytes:
        previous_states = session_record.previous_session_states()
        state = session_record.session_state

        try:
            return self._decrypt_with_state(state, message, rng)
        except OldCounterError:
            # The reference returns ErrOldCounter immediately without trying
            # archived states — a replay is a replay in every state.
            raise
        except SignalError as first_error:
            for i, previous in enumerate(previous_states):
                try:
                    plaintext = self._decrypt_with_state(previous, message, rng)
                except (OldCounterError, SignalError):
                    continue
                # Promote the state that decrypted the message.
                previous_states.pop(i)
                session_record.previous_states = previous_states
                session_record.promote_state(previous)
                return plaintext
            # Keep the *cause*: "no valid session state" on its own says nothing
            # about whether this was a MAC failure (wrong key material), a
            # version mismatch, or an unusable state.  The caller and the
            # operator both need the distinction.
            raise NoValidSessionsError(
                f"no valid session state for this message ({type(first_error).__name__})"
            ) from first_error

    def _decrypt_with_state(
        self, state: SessionState, message: SignalMessage, rng: RandomProvider
    ) -> bytes:
        if not state.has_sender_chain():
            raise UninitializedSessionError("session state has no sending chain")
        if message.message_version() != state.session_version:
            if message.message_version() <= CURRENT_VERSION:
                raise OldMessageVersionError("message version predates the session")
            raise WrongMessageVersionError("message version is newer than the session")

        chain_key = ratchet.get_or_create_chain_key(
            state, message.sender_ratchet_key(), rng
        )
        try:
            message_keys = ratchet.get_or_create_message_keys(
                state, message.sender_ratchet_key(), chain_key, message.counter
            )
        except OldCounterError as exc:
            # The reference wraps this on the way out of decrypt-with-state.
            raise OldCounterError(
                exc.chain_index, exc.counter, prefix="failed to get or create message keys: "
            ) from exc
        except TooFarIntoFutureError as exc:
            raise TooFarIntoFutureError(
                "failed to get or create message keys: " + str(exc)
            ) from exc

        message.verify_mac(
            state.remote_identity,
            state.local_identity,
            message_keys.mac_key,
        )
        plaintext = aes_cipher.decrypt(
            message_keys.cipher_key, message_keys.iv, message.body()
        )
        state.clear_unacknowledged_prekey_message()
        return plaintext


__all__ = [
    "InMemoryIdentityKeyStore",
    "InMemoryPreKeyStore",
    "InMemorySessionStore",
    "InMemorySignedPreKeyStore",
    "SessionBuilder",
    "SessionCipher",
]
