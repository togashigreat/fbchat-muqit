"""Strict offline codecs for the Messenger Armadillo XMA envelope.

This module deliberately exposes only the XMA extended-content payload established by
our Messenger application-path investigation.  Other generated protobuf variants are
kept available at the wire boundary but are not silently given semantic meaning here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

from google.protobuf.message import DecodeError, Message

from .proto.waArmadilloApplication import WAArmadilloApplication_pb2 as app
from .proto.waArmadilloXMA import WAArmadilloXMA_pb2 as xma
from .proto.waCommon import WACommon_pb2 as common


class ArmadilloCodecError(ValueError):
    """Invalid or unsupported Armadillo application value."""


def _bytes(value: bytes | None, name: str) -> bytes | None:
    if value is not None and (not isinstance(value, bytes)):
        raise ArmadilloCodecError(f"{name} must be bytes or None")
    return value


def _text(value: str | None, name: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ArmadilloCodecError(f"{name} must be str or None")
    if value is not None:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ArmadilloCodecError(f"{name} must be valid UTF-8") from exc
    return value


def _integer(value: int | None, name: str, low: int, high: int) -> int | None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise ArmadilloCodecError(f"{name} must be an integer or None")
    if value is not None and not low <= value <= high:
        raise ArmadilloCodecError(f"{name} is out of range")
    return value


def _enum(value: int | None, name: str, descriptor: Any) -> int | None:
    value = _integer(value, name, -(1 << 31), (1 << 31) - 1)
    if value is not None and descriptor.values_by_number.get(value) is None:
        raise ArmadilloCodecError(f"invalid {name}")
    return value


def _set_if(message: Message, field_name: str, value: Any) -> None:
    if value is not None:
        setattr(message, field_name, value)


def _copy_subprotocol(target: Message, value: "SubProtocol") -> None:
    target.CopyFrom(value.to_message())


@dataclass(frozen=True)
class SubProtocol:
    """The supported WACommon.SubProtocol presence-preserving value."""

    payload: bytes | None = None
    version: int | None = None

    def __post_init__(self) -> None:
        _bytes(self.payload, "payload")
        _integer(self.version, "version", -(1 << 31), (1 << 31) - 1)

    def to_message(self) -> common.SubProtocol:
        message = common.SubProtocol()
        _set_if(message, "payload", self.payload)
        _set_if(message, "version", self.version)
        return message

    @classmethod
    def from_message(cls, message: common.SubProtocol) -> "SubProtocol":
        if not isinstance(message, common.SubProtocol):
            raise ArmadilloCodecError("expected WACommon.SubProtocol")
        return cls(
            payload=message.payload if message.HasField("payload") else None,
            version=message.version if message.HasField("version") else None,
        )


@dataclass(frozen=True)
class CTA:
    """A supported XMA call-to-action button."""

    button_type: int | None = None
    title: str | None = None
    action_url: str | None = None
    native_url: str | None = None
    cta_type: str | None = None
    action_content_blob: str | None = None

    def __post_init__(self) -> None:
        _enum(self.button_type, "button_type", xma.ExtendedContentMessage.CtaButtonType.DESCRIPTOR)
        for name in ("title", "action_url", "native_url", "cta_type", "action_content_blob"):
            _text(getattr(self, name), name)

    def to_message(self) -> xma.ExtendedContentMessage.CTA:
        message = xma.ExtendedContentMessage.CTA()
        for source, target in (
            ("button_type", "buttonType"), ("title", "title"),
            ("action_url", "actionURL"), ("native_url", "nativeURL"),
            ("cta_type", "ctaType"), ("action_content_blob", "actionContentBlob"),
        ):
            _set_if(message, target, getattr(self, source))
        return message

    @classmethod
    def from_message(cls, message: xma.ExtendedContentMessage.CTA) -> "CTA":
        if not isinstance(message, xma.ExtendedContentMessage.CTA):
            raise ArmadilloCodecError("expected XMA CTA")
        return cls(
            button_type=message.buttonType if message.HasField("buttonType") else None,
            title=message.title if message.HasField("title") else None,
            action_url=message.actionURL if message.HasField("actionURL") else None,
            native_url=message.nativeURL if message.HasField("nativeURL") else None,
            cta_type=message.ctaType if message.HasField("ctaType") else None,
            action_content_blob=message.actionContentBlob if message.HasField("actionContentBlob") else None,
        )


@dataclass(frozen=True)
class ExtendedContent:
    """Presence-preserving semantic representation of XMA ExtendedContentMessage."""

    associated_message: SubProtocol | None = None
    target_type: int | None = None
    target_username: str | None = None
    target_id: str | None = None
    target_expiring_at_sec: int | None = None
    xma_layout_type: int | None = None
    ctas: tuple[CTA, ...] = field(default_factory=tuple)
    previews: tuple[SubProtocol, ...] = field(default_factory=tuple)
    title_text: str | None = None
    subtitle_text: str | None = None
    max_title_num_of_lines: int | None = None
    max_subtitle_num_of_lines: int | None = None
    favicon: SubProtocol | None = None
    header_image: SubProtocol | None = None
    header_title: str | None = None
    overlay_icon_glyph: int | None = None
    overlay_title: str | None = None
    overlay_description: str | None = None
    sent_with_message_id: str | None = None
    message_text: str | None = None
    header_subtitle: str | None = None
    xma_dataclass: str | None = None
    content_ref: str | None = None
    mentioned_jid: tuple[str, ...] = field(default_factory=tuple)
    xma_dataclass_type: int | None = None
    signed_xma_dataclass_validation: str | None = None
    feature_shared_session_id: str | None = None

    _TEXT_FIELDS: ClassVar[tuple[str, ...]] = (
        "target_username", "target_id", "title_text", "subtitle_text", "header_title",
        "overlay_title", "overlay_description", "sent_with_message_id", "message_text",
        "header_subtitle", "xma_dataclass", "content_ref", "signed_xma_dataclass_validation",
        "feature_shared_session_id",
    )

    def __post_init__(self) -> None:
        if self.associated_message is not None and not isinstance(self.associated_message, SubProtocol):
            raise ArmadilloCodecError("associated_message must be SubProtocol or None")
        if self.favicon is not None and not isinstance(self.favicon, SubProtocol):
            raise ArmadilloCodecError("favicon must be SubProtocol or None")
        if self.header_image is not None and not isinstance(self.header_image, SubProtocol):
            raise ArmadilloCodecError("header_image must be SubProtocol or None")
        _enum(self.target_type, "target_type", xma.ExtendedContentMessage.ExtendedContentType.DESCRIPTOR)
        _enum(self.xma_layout_type, "xma_layout_type", xma.ExtendedContentMessage.XmaLayoutType.DESCRIPTOR)
        _enum(self.overlay_icon_glyph, "overlay_icon_glyph", xma.ExtendedContentMessage.OverlayIconGlyph.DESCRIPTOR)
        _enum(self.xma_dataclass_type, "xma_dataclass_type", xma.ExtendedContentMessage.XmaDataclassType.DESCRIPTOR)
        _integer(self.target_expiring_at_sec, "target_expiring_at_sec", -(1 << 63), (1 << 63) - 1)
        for name in ("max_title_num_of_lines", "max_subtitle_num_of_lines"):
            _integer(getattr(self, name), name, 0, (1 << 32) - 1)
        for name in self._TEXT_FIELDS:
            _text(getattr(self, name), name)
        if not isinstance(self.ctas, tuple) or not all(isinstance(v, CTA) for v in self.ctas):
            raise ArmadilloCodecError("ctas must be a tuple of CTA values")
        if not isinstance(self.previews, tuple) or not all(isinstance(v, SubProtocol) for v in self.previews):
            raise ArmadilloCodecError("previews must be a tuple of SubProtocol values")
        if not isinstance(self.mentioned_jid, tuple):
            raise ArmadilloCodecError("mentioned_jid must be a tuple")
        for value in self.mentioned_jid:
            _text(value, "mentioned_jid")

    def to_message(self) -> xma.ExtendedContentMessage:
        message = xma.ExtendedContentMessage()
        scalars = {
            "targetType": self.target_type, "targetUsername": self.target_username,
            "targetID": self.target_id, "targetExpiringAtSec": self.target_expiring_at_sec,
            "xmaLayoutType": self.xma_layout_type, "titleText": self.title_text,
            "subtitleText": self.subtitle_text, "maxTitleNumOfLines": self.max_title_num_of_lines,
            "maxSubtitleNumOfLines": self.max_subtitle_num_of_lines, "headerTitle": self.header_title,
            "overlayIconGlyph": self.overlay_icon_glyph, "overlayTitle": self.overlay_title,
            "overlayDescription": self.overlay_description, "sentWithMessageID": self.sent_with_message_id,
            "messageText": self.message_text, "headerSubtitle": self.header_subtitle,
            "xmaDataclass": self.xma_dataclass, "contentRef": self.content_ref,
            "xmaDataclassType": self.xma_dataclass_type,
            "signedXmaDataclassValidation": self.signed_xma_dataclass_validation,
            "featureSharedSessionID": self.feature_shared_session_id,
        }
        for name, value in scalars.items():
            _set_if(message, name, value)
        if self.associated_message is not None:
            _copy_subprotocol(message.associatedMessage, self.associated_message)
        if self.favicon is not None:
            _copy_subprotocol(message.favicon, self.favicon)
        if self.header_image is not None:
            _copy_subprotocol(message.headerImage, self.header_image)
        message.ctas.extend(v.to_message() for v in self.ctas)
        message.previews.extend(v.to_message() for v in self.previews)
        message.mentionedJID.extend(self.mentioned_jid)
        return message

    @classmethod
    def from_message(cls, message: xma.ExtendedContentMessage) -> "ExtendedContent":
        if not isinstance(message, xma.ExtendedContentMessage):
            raise ArmadilloCodecError("expected XMA ExtendedContentMessage")
        supported = {"associatedMessage", "targetType", "targetUsername", "targetID", "targetExpiringAtSec", "xmaLayoutType", "ctas", "previews", "titleText", "subtitleText", "maxTitleNumOfLines", "maxSubtitleNumOfLines", "favicon", "headerImage", "headerTitle", "overlayIconGlyph", "overlayTitle", "overlayDescription", "sentWithMessageID", "messageText", "headerSubtitle", "xmaDataclass", "contentRef", "mentionedJID", "xmaDataclassType", "signedXmaDataclassValidation", "featureSharedSessionID"}
        unsupported = {field.name for field, _ in message.ListFields()} - supported
        if unsupported:
            raise ArmadilloCodecError(f"unsupported XMA fields: {', '.join(sorted(unsupported))}")
        has = lambda name: message.HasField(name)
        return cls(
            associated_message=SubProtocol.from_message(message.associatedMessage) if has("associatedMessage") else None,
            target_type=message.targetType if has("targetType") else None,
            target_username=message.targetUsername if has("targetUsername") else None,
            target_id=message.targetID if has("targetID") else None,
            target_expiring_at_sec=message.targetExpiringAtSec if has("targetExpiringAtSec") else None,
            xma_layout_type=message.xmaLayoutType if has("xmaLayoutType") else None,
            ctas=tuple(CTA.from_message(v) for v in message.ctas),
            previews=tuple(SubProtocol.from_message(v) for v in message.previews),
            title_text=message.titleText if has("titleText") else None,
            subtitle_text=message.subtitleText if has("subtitleText") else None,
            max_title_num_of_lines=message.maxTitleNumOfLines if has("maxTitleNumOfLines") else None,
            max_subtitle_num_of_lines=message.maxSubtitleNumOfLines if has("maxSubtitleNumOfLines") else None,
            favicon=SubProtocol.from_message(message.favicon) if has("favicon") else None,
            header_image=SubProtocol.from_message(message.headerImage) if has("headerImage") else None,
            header_title=message.headerTitle if has("headerTitle") else None,
            overlay_icon_glyph=message.overlayIconGlyph if has("overlayIconGlyph") else None,
            overlay_title=message.overlayTitle if has("overlayTitle") else None,
            overlay_description=message.overlayDescription if has("overlayDescription") else None,
            sent_with_message_id=message.sentWithMessageID if has("sentWithMessageID") else None,
            message_text=message.messageText if has("messageText") else None,
            header_subtitle=message.headerSubtitle if has("headerSubtitle") else None,
            xma_dataclass=message.xmaDataclass if has("xmaDataclass") else None,
            content_ref=message.contentRef if has("contentRef") else None,
            mentioned_jid=tuple(message.mentionedJID),
            xma_dataclass_type=message.xmaDataclassType if has("xmaDataclassType") else None,
            signed_xma_dataclass_validation=message.signedXmaDataclassValidation if has("signedXmaDataclassValidation") else None,
            feature_shared_session_id=message.featureSharedSessionID if has("featureSharedSessionID") else None,
        )

    def to_bytes(self) -> bytes:
        return self.to_message().SerializeToString(deterministic=True)


@dataclass(frozen=True)
class ArmadilloEnvelope:
    """Offline Armadillo envelope supporting the established XMA content variant."""

    content: ExtendedContent
    metadata_present: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.content, ExtendedContent):
            raise ArmadilloCodecError("content must be ExtendedContent")
        if not isinstance(self.metadata_present, bool):
            raise ArmadilloCodecError("metadata_present must be bool")

    def to_message(self) -> app.Armadillo:
        message = app.Armadillo()
        message.payload.content.extendedContentMessage.CopyFrom(self.content.to_message())
        if self.metadata_present:
            message.metadata.SetInParent()
        return message

    def to_bytes(self) -> bytes:
        return self.to_message().SerializeToString(deterministic=True)

    @classmethod
    def from_message(cls, message: app.Armadillo) -> "ArmadilloEnvelope":
        if not isinstance(message, app.Armadillo):
            raise ArmadilloCodecError("expected Armadillo message")
        if message.HasField("metadata") and message.metadata.ListFields():
            raise ArmadilloCodecError("unsupported Armadillo metadata fields")
        if not message.HasField("payload"):
            raise ArmadilloCodecError("missing Armadillo payload")
        payload = message.payload
        if payload.WhichOneof("payload") != "content":
            raise ArmadilloCodecError("unsupported Armadillo payload variant")
        content = payload.content
        if content.WhichOneof("content") != "extendedContentMessage":
            raise ArmadilloCodecError("unsupported Armadillo content variant")
        return cls(ExtendedContent.from_message(content.extendedContentMessage), message.HasField("metadata"))

    @classmethod
    def from_bytes(cls, raw: bytes) -> "ArmadilloEnvelope":
        if not isinstance(raw, bytes):
            raise ArmadilloCodecError("raw Armadillo value must be bytes")
        message = app.Armadillo()
        try:
            message.ParseFromString(raw)
        except (DecodeError, TypeError, ValueError) as exc:
            raise ArmadilloCodecError("malformed Armadillo protobuf") from exc
        return cls.from_message(message)
