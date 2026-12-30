"""Decode a decrypted E2EE application payload into a public model.

The wire chain, all of it already decrypted by the Signal layer:

``MessageTransport``
  → ``payload.applicationPayload`` (version 2)
  → ``MessageApplication``
  → ``payload.subProtocol.consumerMessage`` (version 1)
  → ``ConsumerApplication``
  → ``payload`` oneof (``content`` | ``applicationData`` | …)
  → ``content`` oneof (``messageText`` | ``imageMessage`` | …)

Two oneofs matter, and handling only the first is what would silently drop
revokes: a delete is not a content branch, it is
``payload.applicationData.revoke``.  :func:`decode_application` inspects both.

Tolerance follows the reference exactly.  A malformed envelope is an error the
caller nacks; a *recognised but uninterpreted* branch is valid content and is
delivered as a model, never as an error.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Optional

from google.protobuf.message import DecodeError

from ...models.attachment import UnsupportedAttachment
from ...models.enums import E2EESignalType, TextSize
from ...models.events import EditEvent, MessageReaction, MessageUnsend
from ...models.message import (
    E2EEMetadata,
    Mention,
    Message,
    MessageType,
    QuotedMessage,
)
from ...models.thread import ThreadFolder, ThreadType
from ..armadillo.proto.waCommon import WACommon_pb2 as common_pb
from ..armadillo.proto.waConsumerApplication import WAConsumerApplication_pb2 as consumer_pb
from ..armadillo.proto.waMsgApplication import WAMsgApplication_pb2 as application_pb
from ..armadillo.proto.waMsgTransport import WAMsgTransport_pb2 as transport_pb
from .media_messages import (
    decode_audio_message,
    decode_contact_message,
    decode_contacts_array_message,
    decode_document_message,
    decode_image_message,
    decode_location_message,
    decode_sticker_message,
    decode_video_message,
)
from ..transport.node import JID
from ..transport.unpack import E2EEReceiveError

__all__ = [
    "ConsumerEnvelope",
    "DecodedApplication",
    "DecodedMetadata",
    "MessageContext",
    "ReceiveApplicationError",
    "RECOGNIZED_SUB_PROTOCOLS",
    "UnsupportedApplicationEnvelope",
    "decode_application",
    "decode_consumer_application",
    "utc_from_unix",
]


@dataclass(frozen=True, slots=True)
class DecodedMetadata:
    """Message-level metadata carried by ``MessageApplication.Metadata``.

    Plain values only, so the envelope that carries it stays immutable and
    hashable; the protobuf message never leaves this module.
    """

    replied_to: Optional[QuotedMessage] = None
    """The message this one quotes, when the sender replied."""

    is_forwarded: bool = False
    """``Metadata.isForwarded``."""

    forwarding_score: int = 0
    """``Metadata.forwardingScore``; ``0`` when absent."""

    expires_in: Optional[int] = None
    """``chatEphemeralSetting.ephemeralExpiration`` in seconds, or ``None``."""


#: Consumer-application content branch → public message type.  Used to describe
#: an embedded quoted payload, which is not decoded into a full model.
_CONTENT_TYPES = {
    "messageText": MessageType.TEXT,
    "imageMessage": MessageType.IMAGE,
    "stickerMessage": MessageType.STICKER,
    "videoMessage": MessageType.VIDEO,
    "audioMessage": MessageType.AUDIO,
    "documentMessage": MessageType.FILE,
    "contactMessage": MessageType.CONTACT,
    "contactsArrayMessage": MessageType.CONTACT,
    "locationMessage": MessageType.LOCATION,
    "liveLocationMessage": MessageType.LOCATION,
}


class ReceiveApplicationError(E2EEReceiveError):
    """The decrypted application envelope is malformed or unsupported.

    Deterministic for the same bytes; the reference replies 491 and moves on.
    """

    retryable = False


@dataclass(frozen=True, slots=True)
class ConsumerEnvelope:
    """The supported part of a decrypted ``MessageTransport`` payload.

    Receive-side parsing is deliberately tolerant: ``futureProof`` and
    ``metadata`` (franking) are valid on the wire and are accepted, not
    rejected.  Writer-side serialization stays strict in
    :func:`fbchat_muqit.e2ee.send.build_application_payload`.
    """

    consumer_version: int
    consumer_payload: bytes
    text: str | None
    content_type: str | None
    metadata: Optional[DecodedMetadata] = None
    """Message-level metadata (reply, forwarding, expiry), when the envelope
    carried a ``MessageApplication.Metadata`` block."""


@dataclass(frozen=True, slots=True)
class UnsupportedApplicationEnvelope:
    """A recognised non-consumer ``MessageApplication`` subprotocol.

    Returned when the decrypted envelope is valid but carries
    ``businessMessage``/``paymentMessage``/``multiDevice``/``voip``/``armadillo``.
    The reference treats all of these as deliverable content; the receiver may
    still interpret a recognized Armadillo share, otherwise it surfaces the
    branch as an unsupported application message.
    """

    sub_protocol: str
    sub_protocol_version: int | None
    application_payload: bytes
    future_proof: int | None
    metadata: Optional[DecodedMetadata] = None
    """Message-level metadata when the envelope carried a metadata block."""


#: The ``MessageApplication.SubProtocolPayload.subProtocol`` branches the
#: reference decodes.  Any other selection is a schema-level failure and maps
#: to nack 491.
RECOGNIZED_SUB_PROTOCOLS = (
    "consumerMessage",
    "businessMessage",
    "paymentMessage",
    "multiDevice",
    "voip",
    "armadillo",
)


@dataclass(frozen=True, slots=True)
class MessageContext:
    """The stanza metadata every decoded model needs, independent of content."""

    message_id: str
    """The ``<message id>`` attribute."""

    sender: JID
    """The ``<message from>`` JID, already validated by the receiver."""

    timestamp: int | None
    """Unix seconds from the ``t`` attribute, or ``None``."""

    signal_type: Literal["msg", "pkmsg"]
    """The ``<enc type>`` the payload arrived as."""

    metadata: Optional[DecodedMetadata] = None
    """Message-level metadata decoded from ``MessageApplication.Metadata``."""


@dataclass(frozen=True, slots=True)
class DecodedApplication:
    """One decoded consumer application.

    Exactly one of :attr:`model` and :attr:`event` is set for a payload this
    client interprets.  Both are ``None`` only for a payload that carries no
    branch at all, which is still surfaced as an
    :class:`~fbchat_muqit.models.attachment.UnsupportedAttachment` so it cannot vanish.
    """

    model: Optional[Message]
    """The canonical message content, when the payload was a content branch."""

    event: Optional[MessageReaction | EditEvent | MessageUnsend]
    """The canonical action event, when the payload was an application action."""

    content_type: Optional[str]
    """The raw protobuf branch name, for logging and diagnostics."""


def utc_from_unix(seconds: int | None) -> datetime | None:
    """Unix seconds → timezone-aware UTC ``datetime``.

    Explicit conversion in Layer B, as the architecture requires: the models do
    not convert anything, and ``datetime`` fields never hold bare integers.
    """
    if seconds is None:
        return None
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _mentions(text: common_pb.MessageText) -> tuple[Mention, ...]:
    """Map ``MessageText.mentions`` to public :class:`Mention` values.

    Entries without a ``mentionedJID`` cannot name a user and are dropped; they
    carry no offset/length meaning a caller could act on.
    """
    values: list[Mention] = []
    for entry in text.mentions:
        if not entry.mentionedJID:
            continue
        mention_type = None
        if entry.HasField("mentionType"):
            mention_type = common_pb.Mention.MentionType.Name(entry.mentionType)
        values.append(
            Mention(
                user_id=entry.mentionedJID,
                offset=entry.offset if entry.HasField("offset") else 0,
                length=entry.length if entry.HasField("length") else 0,
                mention_type=mention_type,
            )
        )
    return tuple(values)


def _message_application(raw: bytes) -> application_pb.MessageApplication:
    value = application_pb.MessageApplication()
    try:
        value.ParseFromString(raw)
    except (DecodeError, TypeError, ValueError) as exc:
        raise ReceiveApplicationError("malformed MessageApplication") from exc
    return value


def decode_consumer_application(
    raw: bytes,
) -> ConsumerEnvelope | UnsupportedApplicationEnvelope:
    """Decode a decrypted ``MessageTransport`` payload.

    Tolerant by design: ``payload.futureProof`` and ``metadata`` (franking) are
    legitimate wire fields, so their presence is accepted rather than rejected.

    Three outcomes, mirroring the reference's Armadillo decode:

    * ``consumerMessage`` → :class:`ConsumerEnvelope`.
    * any other branch the reference recognises → :class:`UnsupportedApplicationEnvelope`.
      This is **valid content**, not an error: the reference dispatches it and
      sends a delivery receipt.
    * anything else — no subprotocol selected, an unknown branch, or a
      non-subProtocol content variant — → :class:`ReceiveApplicationError`, which
      the caller nacks with 491.
    """
    transport = transport_pb.MessageTransport()
    try:
        transport.ParseFromString(raw)
    except (DecodeError, TypeError, ValueError) as exc:
        raise ReceiveApplicationError("malformed MessageTransport") from exc
    if not transport.HasField("payload") or not transport.payload.HasField("applicationPayload"):
        raise ReceiveApplicationError("missing MessageTransport application payload")
    application_payload = transport.payload.applicationPayload
    if not application_payload.HasField("version") or application_payload.version != 2:
        # `decodeArmadillo` rejects any other transport version with an error,
        # which the reference reports as a protobuf failure (nack 491).
        raise ReceiveApplicationError("unsupported MessageTransport application version")
    if not application_payload.HasField("payload"):
        raise ReceiveApplicationError("missing MessageApplication payload bytes")
    application = application_pb.MessageApplication()
    try:
        application.ParseFromString(bytes(application_payload.payload))
    except (DecodeError, TypeError, ValueError) as exc:
        raise ReceiveApplicationError("malformed MessageApplication") from exc
    if not application.HasField("payload"):
        raise ReceiveApplicationError("missing MessageApplication payload")
    if application.payload.WhichOneof("content") != "subProtocol":
        raise ReceiveApplicationError("unsupported MessageApplication content")
    sub_protocol = application.payload.subProtocol
    branch = sub_protocol.WhichOneof("subProtocol")
    if branch is None or branch not in RECOGNIZED_SUB_PROTOCOLS:
        raise ReceiveApplicationError("unsupported MessageApplication subprotocol")
    metadata = (
        _decode_metadata(application.metadata)
        if application.HasField("metadata")
        else None
    )
    if branch != "consumerMessage":
        selected = getattr(sub_protocol, branch)
        return UnsupportedApplicationEnvelope(
            sub_protocol=branch,
            sub_protocol_version=selected.version if selected.HasField("version") else None,
            application_payload=bytes(selected.payload) if selected.HasField("payload") else b"",
            future_proof=sub_protocol.futureProof
            if sub_protocol.HasField("futureProof") else None,
            metadata=metadata,
        )
    consumer_message = sub_protocol.consumerMessage
    if consumer_message.version != 1:
        # `ConsumerApplication.Decode()` rejects other versions with an error,
        # which the reference reports as a protobuf failure (nack 491).
        raise ReceiveApplicationError("unsupported ConsumerApplication version")
    if consumer_message.payload is None or not consumer_message.payload:
        raise ReceiveApplicationError("missing ConsumerApplication payload")
    consumer_bytes = bytes(consumer_message.payload)
    consumer = consumer_pb.ConsumerApplication()
    try:
        consumer.ParseFromString(consumer_bytes)
    except (DecodeError, TypeError, ValueError) as exc:
        raise ReceiveApplicationError("malformed ConsumerApplication") from exc
    text, content_type = _consumer_text(consumer)
    return ConsumerEnvelope(
        consumer_message.version, consumer_bytes, text, content_type, metadata
    )


def _decode_metadata(metadata) -> DecodedMetadata:
    """Read the message-level metadata that applies to every content branch."""
    expires_in = None
    if metadata.HasField("chatEphemeralSetting"):
        setting = metadata.chatEphemeralSetting
        if setting.HasField("ephemeralExpiration") and setting.ephemeralExpiration > 0:
            expires_in = setting.ephemeralExpiration
    return DecodedMetadata(
        replied_to=_decode_quoted(metadata),
        is_forwarded=metadata.isForwarded if metadata.HasField("isForwarded") else False,
        forwarding_score=(
            metadata.forwardingScore if metadata.HasField("forwardingScore") else 0
        ),
        expires_in=expires_in,
    )


def _decode_quoted(metadata) -> Optional[QuotedMessage]:
    """Read ``Metadata.quotedMessage`` into the public reply reference.

    A quote without a stanza id cannot be matched to a message, so it is
    dropped rather than delivered as a reply to nothing.  ``participant`` and
    ``remoteJID`` are optional on the wire and stay ``None`` when absent.
    """
    if not metadata.HasField("quotedMessage"):
        return None
    quoted = metadata.quotedMessage
    stanza_id = quoted.stanzaID if quoted.HasField("stanzaID") else ""
    if not stanza_id:
        return None
    participant = (
        quoted.participant
        if quoted.HasField("participant") and quoted.participant
        else None
    )
    # The wire participant is a JID ("<user>@msgr"); the model exposes the bare
    # user id, matching ``Message.sender_id`` and the rest of the public
    # surface.  The send path adds the JID form back when quoting.
    sender_id = participant.split("@", 1)[0] if participant else None
    thread_id = (
        quoted.remoteJID if quoted.HasField("remoteJID") and quoted.remoteJID else None
    )
    content_type, text = _quoted_content(quoted)
    return QuotedMessage(stanza_id, sender_id, thread_id, content_type, text)


def _quoted_content(quoted) -> tuple[Optional[MessageType], Optional[str]]:
    """Describe the quoted payload, when the sender embedded one.

    Messenger's own clients send only the reference, so this is normally
    ``(None, None)``.  When a payload is present it is parsed far enough to name
    the branch and, for text, the body — not into a full model, which would
    require stanza fields a quote does not have.
    """
    if not quoted.HasField("payload"):
        return None, None
    payload = quoted.payload
    if payload.WhichOneof("content") != "subProtocol":
        return None, None
    sub_protocol = payload.subProtocol
    if sub_protocol.WhichOneof("subProtocol") != "consumerMessage":
        return None, None
    message = sub_protocol.consumerMessage
    if not message.HasField("version") or message.version != 1:
        return None, None
    if not message.HasField("payload") or not message.payload:
        return None, None
    consumer = consumer_pb.ConsumerApplication()
    try:
        consumer.ParseFromString(bytes(message.payload))
    except (DecodeError, TypeError, ValueError):
        return None, None
    if (
        not consumer.HasField("payload")
        or consumer.payload.WhichOneof("payload") != "content"
    ):
        return None, None
    content = consumer.payload.content
    branch = content.WhichOneof("content")
    if not branch:
        return None, None
    text = None
    if branch == "messageText" and content.messageText.HasField("text"):
        text = content.messageText.text
    return _CONTENT_TYPES.get(branch), text


def _text_size(consumer: consumer_pb.ConsumerApplication) -> Optional[TextSize]:
    """Read ``ConsumerApplication.Metadata.specialTextSize``, when present."""
    if not consumer.HasField("metadata"):
        return None
    metadata = consumer.metadata
    if not metadata.HasField("specialTextSize"):
        return None
    name = consumer_pb.ConsumerApplication.Metadata.SpecialTextSize.Name(
        metadata.specialTextSize
    )
    try:
        return TextSize(name.lower())
    except ValueError:
        return None


def _consumer_text(consumer: consumer_pb.ConsumerApplication) -> tuple[str | None, str | None]:
    """Extract the supported text branch, if this payload carries one."""
    if not consumer.HasField("payload"):
        return None, None
    if consumer.payload.WhichOneof("payload") != "content":
        return None, None
    content = consumer.payload.content
    content_type = content.WhichOneof("content")
    if content_type == "messageText":
        return (content.messageText.text or None), content_type
    return None, content_type


def decode_application(
    consumer: consumer_pb.ConsumerApplication,
    context: MessageContext,
) -> DecodedApplication:
    """Decode one parsed ``ConsumerApplication`` into a public model or event.

    Both oneofs are inspected:

    * ``payload`` selects ``content`` (ordinary messages) or ``applicationData``
      (actions such as a revoke).
    * ``content`` selects the message branch.

    A branch without a model yet becomes a canonical ``Message`` carrying an :class:`UnsupportedAttachment`
    the branch name, so an image arriving before M2 is visible rather than
    dropped.  Nothing on this path raises for an unknown branch: only a
    structurally invalid payload does, and that is decided before this call.
    """
    payload_branch = (
        consumer.payload.WhichOneof("payload") if consumer.HasField("payload") else None
    )
    if payload_branch == "applicationData":
        return _decode_application_data(consumer, context)
    if payload_branch != "content":
        return DecodedApplication(
            model=Message(
                **_common(context),
                message_type=MessageType.UNSUPPORTED,
                attachments=(
                    UnsupportedAttachment(
                        raw_content_type=payload_branch or "<none>",
                        application_payload=consumer.SerializeToString(
                            deterministic=True
                        ),
                    ),
                ),
            ),
            event=None,
            content_type=payload_branch,
        )
    content = consumer.payload.content
    branch = content.WhichOneof("content")
    if branch == "messageText":
        return DecodedApplication(
            model=Message(
                **_common(context, text_size=_text_size(consumer)),
                message_type=MessageType.TEXT,
                text=content.messageText.text or "",
                mentions=_mentions(content.messageText),
            ),
            event=None,
            content_type=branch,
        )
    if branch == "reactionMessage":
        return _decode_reaction(consumer, content.reactionMessage, context)
    if branch == "editMessage":
        return _decode_edit(consumer, content.editMessage, context)
    if branch == "locationMessage":
        return DecodedApplication(
            model=decode_location_message(
                content.locationMessage, _common(context)
            ),
            event=None,
            content_type=branch,
        )
    if branch == "imageMessage":
        model = decode_image_message(content.imageMessage, _common(context))
    elif branch == "stickerMessage":
        model = decode_sticker_message(content.stickerMessage, _common(context))
    elif branch == "videoMessage":
        model = decode_video_message(content.videoMessage, _common(context))
    elif branch == "audioMessage":
        model = decode_audio_message(content.audioMessage, _common(context))
    elif branch == "documentMessage":
        model = decode_document_message(content.documentMessage, _common(context))
    elif branch == "contactMessage":
        model = decode_contact_message(content.contactMessage, _common(context))
    elif branch == "contactsArrayMessage":
        model = decode_contacts_array_message(
            content.contactsArrayMessage, _common(context)
        )
    else:
        model = None
    if branch in ("imageMessage", "stickerMessage", "videoMessage",
                  "audioMessage", "documentMessage", "contactMessage",
                  "contactsArrayMessage"):
        if model is not None:
            return DecodedApplication(model=model, event=None, content_type=branch)
        # Recognised branch with an unusable media transport: keep it visible.
        return _unsupported_action(consumer, context, branch, f"content.{branch}")
    return DecodedApplication(
        model=Message(
            **_common(context),
            message_type=MessageType.UNSUPPORTED,
            attachments=(
                UnsupportedAttachment(
                    raw_content_type=branch or "<none>",
                    application_payload=consumer.SerializeToString(deterministic=True),
                ),
            ),
        ),
        event=None,
        content_type=branch,
    )


def _unsupported_action(
    consumer: consumer_pb.ConsumerApplication,
    context: MessageContext,
    branch: str,
    reason: str,
) -> DecodedApplication:
    """Surface an action that cannot be applied as an unsupported attachment.

    An action without a usable target id is not an error on the wire — it is a
    payload we cannot interpret.  Dropping it would lose the fact that something
    arrived, so it is delivered with the branch name and the raw bytes.
    """
    return DecodedApplication(
        model=Message(
            **_common(context),
            message_type=MessageType.UNSUPPORTED,
            attachments=(
                UnsupportedAttachment(
                    raw_content_type=reason,
                    application_payload=consumer.SerializeToString(deterministic=True),
                ),
            ),
        ),
        event=None,
        content_type=branch,
    )


def _decode_reaction(
    consumer: consumer_pb.ConsumerApplication,
    reaction,
    context: MessageContext,
) -> DecodedApplication:
    """``Content.reactionMessage`` → canonical :class:`MessageReaction`.

    An absent or empty ``text`` is a removal — that is the reference's encoding,
    not a special case invented here.
    """
    target_id = reaction.key.ID if reaction.key is not None and reaction.key.ID else ""
    if not target_id:
        return _unsupported_action(
            consumer, context, "reactionMessage", "content.reactionMessage"
        )
    emoji = reaction.text if reaction.HasField("text") else ""
    return DecodedApplication(
        model=None,
        event=MessageReaction(
            thread_id=context.sender.user,
            sender_id=context.sender.user,
            message_id=target_id,
            emoji=emoji,
            removed=not emoji,
            timestamp=_action_timestamp(context, reaction),
            is_e2ee=True,
        ),
        content_type="reactionMessage",
    )


def _decode_edit(
    consumer: consumer_pb.ConsumerApplication,
    edit,
    context: MessageContext,
) -> DecodedApplication:
    """``Content.editMessage`` → :class:`EditEvent`."""
    target_id = edit.key.ID if edit.key is not None and edit.key.ID else ""
    if not target_id:
        return _unsupported_action(consumer, context, "editMessage", "content.editMessage")
    new_text = edit.message.text if edit.HasField("message") else ""
    return DecodedApplication(
        model=None,
        event=EditEvent(
            thread_id=context.sender.user,
            sender_id=context.sender.user,
            message_id=target_id,
            new_text=new_text or "",
            timestamp=_action_timestamp(context, edit),
            is_e2ee=True,
        ),
        content_type="editMessage",
    )


def _action_timestamp(context: MessageContext, action) -> datetime | None:
    """Prefer the action's own millisecond timestamp over the stanza's seconds.

    Reactions and edits carry ``senderTimestampMS``/``timestampMS``.  Falling
    back to the stanza timestamp keeps a model buildable when the sender omitted
    it, and both are converted here rather than in the model.
    """
    for field in ("senderTimestampMS", "timestampMS"):
        # The two action messages name their timestamp differently, so check the
        # descriptor before ``HasField`` — an unknown name raises, it does not
        # return False.
        if field in action.DESCRIPTOR.fields_by_name and action.HasField(field):
            return datetime.fromtimestamp(getattr(action, field) / 1000, tz=timezone.utc)
    return utc_from_unix(context.timestamp)


def _decode_application_data(
    consumer: consumer_pb.ConsumerApplication,
    context: MessageContext,
) -> DecodedApplication:
    """Decode ``payload.applicationData`` — currently only ``revoke``.

    A revoke names its target by ``MessageKey``; it carries no thread of its own,
    so the stanza's thread is used.
    """
    data = consumer.payload.applicationData
    branch = data.WhichOneof("applicationContent")
    if branch == "revoke":
        target = data.revoke.key
        target_id = target.ID if target is not None and target.ID else ""
        if not target_id:
            # A revoke without a target cannot be applied; surface it as
            # unsupported rather than inventing a target id.
            return _unsupported_action(
                consumer, context, "applicationData.revoke", "applicationData.revoke"
            )
        return DecodedApplication(
            model=None,
            event=MessageUnsend(
                thread_id=context.sender.user,
                sender_id=context.sender.user,
                message_id=target_id,
                timestamp=utc_from_unix(context.timestamp),
                is_e2ee=True,
            ),
            content_type="applicationData.revoke",
        )
    return _unsupported_action(
        consumer, context, f"applicationData.{branch or '<none>'}",
        f"applicationData.{branch or '<none>'}",
    )


def _common(context: MessageContext, *, text_size: Optional[TextSize] = None) -> dict:
    """The shared canonical-Message keyword arguments for one stanza."""
    metadata = context.metadata
    return {
        "id": context.message_id,
        "thread_id": context.sender.user,
        "sender_id": context.sender.user,
        "timestamp": utc_from_unix(context.timestamp),
        "thread_type": ThreadType.USER,
        "thread_folder": ThreadFolder.E2EE,
        "replied_to": metadata.replied_to if metadata is not None else None,
        "is_e2ee": True,
        "e2ee_metadata": E2EEMetadata(
            sender_device=context.sender.device,
            signal_type=E2EESignalType(context.signal_type),
            text_size=text_size,
            is_forwarded=(
                metadata.is_forwarded if metadata is not None else False
            ),
            forwarding_score=(
                metadata.forwarding_score if metadata is not None else 0
            ),
            expires_in=metadata.expires_in if metadata is not None else None,
        ),
    }
