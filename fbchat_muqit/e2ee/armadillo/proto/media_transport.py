"""Generic ``WACommon.SubProtocol`` codec for the ``waMediaTransport`` messages.

Messenger does not carry media references inline the way WhatsApp's ``waE2E`` protos
do.  The reference to an encrypted blob lives in a ``waMediaTransport`` message that
is serialized into a ``WACommon.SubProtocol``:

    ImageMessage.image = SubProtocol { payload = serialized ImageTransport, version = 1 }

This module is the Python counterpart of the reference's transport decode helpers.
It stays deliberately generic: one :func:`wrap` and one :func:`unwrap` serve all
six transport messages, because only the version constant differs per type and all
six are currently ``1``.

Deliberate divergence from the reference: the reference's unmarshaller decodes an
absent payload to an empty message, because unmarshalling an empty buffer into a
message is a no-op.  Here an absent payload is rejected.  On this path the
container exists only to carry a transport, so "no payload" means the container
is malformed, not that the transport is empty.  A *present* but empty payload
(``payload = b""``) is still accepted and decodes to an empty message.
"""
from __future__ import annotations

from typing import TypeVar

from google.protobuf.message import DecodeError, Message

from .waCommon import WACommon_pb2 as common

# Per-type transport versions.  The names keep the schema's own spelling so each
# constant can be matched to its ``WAConsumerApplication`` field without
# translation.  All six are 1.
ImageTransportVersion = 1
StickerTransportVersion = 1
VideoTransportVersion = 1
AudioTransportVersion = 1
DocumentTransportVersion = 1
ContactTransportVersion = 1

#: Transport protobuf name → the version its ``SubProtocol`` must carry.
TRANSPORT_VERSIONS: dict[str, int] = {
    "ImageTransport": ImageTransportVersion,
    "StickerTransport": StickerTransportVersion,
    "VideoTransport": VideoTransportVersion,
    "AudioTransport": AudioTransportVersion,
    "DocumentTransport": DocumentTransportVersion,
    "ContactTransport": ContactTransportVersion,
}

_INT32_MIN = -(1 << 31)
_INT32_MAX = (1 << 31) - 1

TransportMessage = TypeVar("TransportMessage", bound=Message)


class MediaTransportCodecError(ValueError):
    """Invalid or unsupported media transport ``SubProtocol``."""


class UnsupportedTransportVersion(MediaTransportCodecError):
    """The ``SubProtocol`` carries a version the transport does not expect."""


class MissingTransportVersion(UnsupportedTransportVersion):
    """The ``SubProtocol`` carries no version at all.

    Reported separately from a wrong version, but still an unsupported version:
    the reference reads an absent version field as ``0`` and rejects it, so
    catching :class:`UnsupportedTransportVersion` remains the complete contract.
    """


class MissingTransportPayload(MediaTransportCodecError):
    """The ``SubProtocol`` carries no payload at all."""


class MalformedTransportPayload(MediaTransportCodecError):
    """The payload is present but does not parse as the expected protobuf."""


def _version(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MediaTransportCodecError(f"{name} must be an int")
    if not _INT32_MIN <= value <= _INT32_MAX:
        raise MediaTransportCodecError(f"{name} is out of int32 range")
    return value


def wrap(transport: Message, version: int) -> common.SubProtocol:
    """Serialize ``transport`` into a ``SubProtocol`` carrying ``version``."""
    if not isinstance(transport, Message):
        raise MediaTransportCodecError("transport must be a protobuf Message")
    version = _version(version, "version")
    return common.SubProtocol(payload=transport.SerializeToString(), version=version)


def unwrap(
    sub_protocol: common.SubProtocol,
    message_type: type[TransportMessage],
    expected_version: int,
) -> TransportMessage:
    """Decode ``sub_protocol`` into a new ``message_type`` instance.

    The version is checked before the payload is touched, matching the reference.
    """
    if not isinstance(sub_protocol, common.SubProtocol):
        raise MediaTransportCodecError("expected WACommon.SubProtocol")
    if not (isinstance(message_type, type) and issubclass(message_type, Message)):
        raise MediaTransportCodecError("message_type must be a protobuf Message class")
    expected_version = _version(expected_version, "expected_version")
    name = message_type.__name__
    if not sub_protocol.HasField("version"):
        raise MissingTransportVersion(f"media transport SubProtocol for {name} has no version")
    if sub_protocol.version != expected_version:
        raise UnsupportedTransportVersion(
            f"unsupported media transport version {sub_protocol.version} "
            f"for {name} (expected {expected_version})"
        )
    if not sub_protocol.HasField("payload"):
        raise MissingTransportPayload(f"media transport SubProtocol for {name} has no payload")
    message = message_type()
    try:
        message.ParseFromString(sub_protocol.payload)
    except (DecodeError, TypeError, ValueError) as exc:
        raise MalformedTransportPayload(
            f"malformed media transport payload for {name}"
        ) from exc
    return message
