"""Signal wire messages: SignalMessage, PreKeySignalMessage, addresses.

Byte-compatible with the Signal Protocol wire format used by the
Messenger/WhatsApp stack (``SignalMessage`` / ``PreKeySignalMessage``).

Hand-written instead of using `protobuf` module as Messenger Mobile App client sends extra protobuf field 7-8 defining KyberKey for post-quantum security which is different from browser client.

Wire layout:

- one ASCII version digit (``'3'`` = 0x33; the low nibble is ignored on parse);
- for SignalMessage: protobuf fields 1..4, then the trailing 8-byte MAC
  (HMAC-SHA256 over ``sender_identity ‖ receiver_identity ‖ version_digit ‖
  protobuf``, truncated to :data:`MAC_LENGTH`; identity keys are included for
  message version >= 3);
- for PreKeySignalMessage: protobuf fields 1..6, no MAC.

The protobuf encoding is hand-rolled: only two tiny messages are needed and
no protobuf runtime may be a dependency.  Fields are emitted in field-number
order; bytes fields are omitted when empty; scalar fields marked
always-present in the reference structs (counter, previous_counter,
registration_id, signed_pre_key_id) are always emitted — including zero —
because those fields use explicit presence.  ``pre_key_id`` is optional and,
matching the reference deserializer quirk, a wire value of 0 parses back as
``None`` (prekey id 0 is not representable).
"""

from __future__ import annotations

import hmac as hmac_module
import hashlib
from dataclasses import dataclass

from .errors import (
    InvalidMacError,
    InvalidMessageError,
    OldMessageVersionError,
    UnknownMessageVersionError,
)

CURRENT_VERSION = 3
UNSUPPORTED_VERSION = 1
WHISPER_TYPE = 2
PREKEY_TYPE = 3
MAC_LENGTH = 8

_WIRETYPE_VARINT = 0
_WIRETYPE_BYTES = 2
_WIRETYPE_FIXED64 = 1
_WIRETYPE_FIXED32 = 5


@dataclass(frozen=True)
class SignalAddress:
    """name:device pair identifying a session endpoint."""

    name: str
    device_id: int

    def __str__(self) -> str:
        return f"{self.name}:{self.device_id}"


# --------------------------------------------------------------------------
# minimal protobuf codec
# --------------------------------------------------------------------------


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        bits = value & 0x7F
        value >>= 7
        if value:
            out.append(bits | 0x80)
        else:
            out.append(bits)
            return bytes(out)


def _pb_bytes(field: int, value: bytes) -> bytes:
    if not value:
        return b""
    return bytes([field << 3 | _WIRETYPE_BYTES]) + _varint(len(value)) + value


def _pb_varint(field: int, value: int) -> bytes:
    return bytes([field << 3 | _WIRETYPE_VARINT]) + _varint(value)


def _parse_fields(data: bytes) -> dict[int, list[int | bytes]]:
    """Parse protobuf fields; unknown fields are skipped, known ones kept.

    Returns a map of field number -> list of values (varint ints or bytes).
    """
    fields: dict[int, list[int | bytes]] = {}
    i = 0
    n = len(data)
    while i < n:
        tag = 0
        shift = 0
        while True:
            if i >= n:
                raise InvalidMessageError("truncated protobuf tag")
            byte = data[i]
            i += 1
            tag |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        field, wire_type = tag >> 3, tag & 0x07
        if wire_type == _WIRETYPE_VARINT:
            value = 0
            shift = 0
            while True:
                if i >= n:
                    raise InvalidMessageError("truncated protobuf varint")
                byte = data[i]
                i += 1
                value |= (byte & 0x7F) << shift
                shift += 7
                if not byte & 0x80:
                    break
            fields.setdefault(field, []).append(value)
        elif wire_type == _WIRETYPE_BYTES:
            length = 0
            shift = 0
            while True:
                if i >= n:
                    raise InvalidMessageError("truncated protobuf length")
                byte = data[i]
                i += 1
                length |= (byte & 0x7F) << shift
                shift += 7
                if not byte & 0x80:
                    break
            if i + length > n:
                raise InvalidMessageError("protobuf field extends past end")
            fields.setdefault(field, []).append(data[i : i + length])
            i += length
        elif wire_type == _WIRETYPE_FIXED64:
            if i + 8 > n:
                raise InvalidMessageError("truncated protobuf fixed64")
            i += 8
        elif wire_type == _WIRETYPE_FIXED32:
            if i + 4 > n:
                raise InvalidMessageError("truncated protobuf fixed32")
            i += 4
        else:
            raise InvalidMessageError(f"unsupported protobuf wire type {wire_type}")
    return fields


def _first(fields: dict[int, list[int | bytes]], field: int) -> int | bytes | None:
    values = fields.get(field)
    return values[0] if values else None


# --------------------------------------------------------------------------
# SignalMessage
# --------------------------------------------------------------------------


def _mac(mac_key: bytes, sender_identity: bytes, receiver_identity: bytes, serialized: bytes) -> bytes:
    digest = hmac_module.new(mac_key, digestmod=hashlib.sha256)
    if sender_identity is not None:
        digest.update(sender_identity)
    if receiver_identity is not None:
        digest.update(receiver_identity)
    digest.update(serialized)
    return digest.digest()[:MAC_LENGTH]


class SignalMessage:
    """A message encrypted under the current sending chain."""

    __slots__ = (
        "version",
        "counter",
        "previous_counter",
        "ratchet_key",
        "ciphertext",
        "mac",
        "serialized",
    )

    def __init__(
        self,
        version: int,
        counter: int,
        previous_counter: int,
        ratchet_key: bytes,
        ciphertext: bytes,
        mac: bytes | None = None,
        serialized: bytes | None = None,
    ) -> None:
        self.version = version
        self.counter = counter
        self.previous_counter = previous_counter
        self.ratchet_key = ratchet_key  # serialized 33 bytes
        self.ciphertext = ciphertext
        self.mac = mac
        # The exact protobuf bytes this message was received as, excluding the
        # version digit and the trailing MAC.  The MAC covers these bytes, so
        # they must be preserved verbatim: a peer may include protobuf fields
        # this implementation does not model (Messenger's mobile clients set
        # field 7 on every SignalMessage), and re-serializing from the parsed
        # fields would silently drop them and fail verification.
        self.serialized = serialized

    @classmethod
    def create(
        cls,
        version: int,
        counter: int,
        previous_counter: int,
        mac_key: bytes,
        sender_ratchet_key: bytes,
        ciphertext: bytes,
        sender_identity_key: bytes,
        receiver_identity_key: bytes,
    ) -> "SignalMessage":
        """Build and MAC a message."""
        message = cls(version, counter, previous_counter, sender_ratchet_key, ciphertext)
        serialized = message._serialize_without_mac()
        prefix = str(version).encode()
        message.mac = _mac(
            mac_key, sender_identity_key, receiver_identity_key, prefix + serialized
        )
        return message

    def _protobuf(self) -> bytes:
        return (
            _pb_bytes(1, self.ratchet_key)
            + _pb_varint(2, self.counter)
            + _pb_varint(3, self.previous_counter)
            + _pb_bytes(4, self.ciphertext)
        )

    def _serialize_without_mac(self) -> bytes:
        return self._protobuf()

    def serialize(self) -> bytes:
        """Version digit + protobuf + MAC.

        A message parsed from the wire re-serializes to its original bytes, so
        protobuf fields this implementation does not model survive a round trip
        (and keep the MAC valid if the message is ever re-sent).
        """
        if self.mac is None:
            raise InvalidMessageError("signal message has no MAC; use create()")
        body = self.serialized if self.serialized is not None else self._protobuf()
        return str(self.version).encode() + body + self.mac

    def message_version(self) -> int:
        return self.version

    def body(self) -> bytes:
        return self.ciphertext

    def sender_ratchet_key(self) -> bytes:
        return self.ratchet_key

    def type(self) -> int:
        return WHISPER_TYPE

    @classmethod
    def from_bytes(cls, serialized: bytes) -> "SignalMessage":
        if len(serialized) < 1 + MAC_LENGTH:
            raise InvalidMessageError("signal message too short")
        version = serialized[0] >> 4
        if version <= UNSUPPORTED_VERSION:
            raise OldMessageVersionError(f"old message version {version}")
        if version > CURRENT_VERSION:
            raise UnknownMessageVersionError(f"unknown message version {version}")
        body = serialized[1:-MAC_LENGTH]
        mac = serialized[-MAC_LENGTH:]
        fields = _parse_fields(body)
        ratchet_key = _first(fields, 1)
        ciphertext = _first(fields, 4)
        if not isinstance(ratchet_key, bytes) or not isinstance(ciphertext, bytes):
            raise InvalidMessageError("incomplete signal message")
        counter = _first(fields, 2)
        previous_counter = _first(fields, 3)
        return cls(
            version,
            counter if isinstance(counter, int) else 0,
            previous_counter if isinstance(previous_counter, int) else 0,
            ratchet_key,
            ciphertext,
            mac,
            serialized=bytes(body),
        )

    def verify_mac(
        self, sender_identity_key: bytes, receiver_identity_key: bytes, mac_key: bytes
    ) -> None:
        """Raise :class:`InvalidMacError` unless the MAC matches.

        Verification always uses the bytes this message arrived as.  The MAC
        covers ``version || serialized_protobuf`` and is never recomputed from a
        re-serialization, because
        a peer may include fields this implementation does not model; Messenger
        mobile clients set ``SignalMessage`` field 7 on every message, and
        re-serializing from the parsed fields would drop it and fail the MAC.
        """
        if self.mac is None:
            raise InvalidMacError("signal message has no MAC")
        body = self.serialized if self.serialized is not None else self._protobuf()
        expected = _mac(
            mac_key,
            sender_identity_key,
            receiver_identity_key,
            str(self.version).encode() + body,
        )
        if not hmac_module.compare_digest(expected, self.mac):
            raise InvalidMacError("message MAC verification failed")

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, SignalMessage)
            and self.version == other.version
            and self.counter == other.counter
            and self.previous_counter == other.previous_counter
            and self.ratchet_key == other.ratchet_key
            and self.ciphertext == other.ciphertext
            and self.mac == other.mac
        )

    def __repr__(self) -> str:
        return (
            f"SignalMessage(v={self.version}, counter={self.counter}, "
            f"previous_counter={self.previous_counter})"
        )


# --------------------------------------------------------------------------
# PreKeySignalMessage
# --------------------------------------------------------------------------


class PreKeySignalMessage:
    """A SignalMessage wrapped for first-contact session establishment."""

    __slots__ = (
        "version",
        "registration_id",
        "pre_key_id",
        "signed_pre_key_id",
        "base_key",
        "identity_key",
        "message",
        "serialized",
    )

    def __init__(
        self,
        version: int,
        registration_id: int,
        pre_key_id: int | None,
        signed_pre_key_id: int,
        base_key: bytes,
        identity_key: bytes,
        message: SignalMessage,
        serialized: bytes | None = None,
    ) -> None:
        self.version = version
        self.registration_id = registration_id
        self.pre_key_id = pre_key_id
        self.signed_pre_key_id = signed_pre_key_id
        self.base_key = base_key  # serialized 33 bytes
        self.identity_key = identity_key  # serialized 33 bytes
        self.message = message
        # Protobuf bytes as received, excluding the version digit.  A peer may
        # include fields this implementation does not model — Messenger's spec
        # defines kyberPreKeyId (7) and kyberCiphertext (8) on this message —
        # and re-encoding from the parsed fields would silently drop them.
        self.serialized = serialized

    @classmethod
    def create(
        cls,
        version: int,
        registration_id: int,
        pre_key_id: int | None,
        signed_pre_key_id: int,
        base_key: bytes,
        identity_key: bytes,
        message: SignalMessage,
    ) -> "PreKeySignalMessage":
        return cls(
            version, registration_id, pre_key_id, signed_pre_key_id, base_key, identity_key, message
        )

    def serialize(self) -> bytes:
        if self.serialized is not None:
            return str(self.version).encode() + self.serialized
        pre_key_field = b""
        if self.pre_key_id is not None:
            pre_key_field = _pb_varint(1, self.pre_key_id)
        return (
            str(self.version).encode()
            + pre_key_field
            + _pb_bytes(2, self.base_key)
            + _pb_bytes(3, self.identity_key)
            + _pb_bytes(4, self.message.serialize())
            + _pb_varint(5, self.registration_id)
            + _pb_varint(6, self.signed_pre_key_id)
        )

    def message_version(self) -> int:
        return self.version

    def type(self) -> int:
        return PREKEY_TYPE

    def whisper_message(self) -> SignalMessage:
        return self.message

    @classmethod
    def from_bytes(cls, serialized: bytes) -> "PreKeySignalMessage":
        if len(serialized) < 1:
            raise InvalidMessageError("prekey message too short")
        version = serialized[0] >> 4
        if version <= UNSUPPORTED_VERSION:
            raise OldMessageVersionError(f"old message version {version} (prekey message)")
        if version > CURRENT_VERSION:
            raise UnknownMessageVersionError(f"unknown message version {version} (prekey message)")
        fields = _parse_fields(serialized[1:])
        base_key = _first(fields, 2)
        identity_key = _first(fields, 3)
        message_bytes = _first(fields, 4)
        if (
            not isinstance(base_key, bytes)
            or not isinstance(identity_key, bytes)
            or not isinstance(message_bytes, bytes)
        ):
            raise InvalidMessageError("incomplete prekey message")
        inner = SignalMessage.from_bytes(message_bytes)
        registration_id = _first(fields, 5)
        signed_pre_key_id = _first(fields, 6)
        pre_key_id = _first(fields, 1)
        return cls(
            version,
            registration_id if isinstance(registration_id, int) else 0,
            # Quirk: a prekey id of 0 maps to "empty", so id 0 is not
            # representable on the wire.
            pre_key_id if isinstance(pre_key_id, int) and pre_key_id != 0 else None,
            signed_pre_key_id if isinstance(signed_pre_key_id, int) else 0,
            base_key,
            identity_key,
            inner,
            serialized=bytes(serialized[1:]),
        )

    def __repr__(self) -> str:
        return (
            f"PreKeySignalMessage(v={self.version}, pre_key_id={self.pre_key_id}, "
            f"signed_pre_key_id={self.signed_pre_key_id})"
        )


__all__ = [
    "CURRENT_VERSION",
    "MAC_LENGTH",
    "PREKEY_TYPE",
    "UNSUPPORTED_VERSION",
    "WHISPER_TYPE",
    "PreKeySignalMessage",
    "SignalAddress",
    "SignalMessage",
]
