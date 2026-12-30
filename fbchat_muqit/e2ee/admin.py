"""Decode E2EE admin messages (thread-setting bubbles).

On an encrypted thread a settings change is delivered as an **admin message**:
a ``BackupMessage`` whose field 7 is ``miTransportAdminMessage`` (a
``Subprotocol{payload, version}`` wrapping a ``MiTransportAdminMessage``).  The
browser renders those as the "You changed the theme to …" bubbles.

Where they arrive, verified live (2026-12-10): the E2EE metadata mailbox, as a
``FBGenericMessageMessagingPayload`` whose
``message.content.protobuf_stanzas.top_level_protobuf_unencrypted
.unencrypted_protobuf`` is a base64 ``BackupMessage``.  Nothing arrives on the
encrypted message channel for a settings change, which is why the Signal receive
path never sees one.

The wire format is decoded with the vendored schemas, not by hand:

- ``armadillo/proto/waArmadilloBackupMessage/WAArmadilloBackupMessage.proto``
- ``armadillo/proto/waArmadilloBackupCommon/WAArmadilloBackupCommon.proto``
  (``Subprotocol`` / ``Metadata``)
- ``armadillo/proto/waArmadilloMiTransportAdminMessage/WAArmadilloMiTransportAdminMessage.proto``

``BackupMessage`` carries ``metadata`` (field 1) and a oneof ``payload``;
``miTransportAdminMessage`` (field 7) is a ``Subprotocol`` whose ``payload``
bytes are a ``MiTransportAdminMessage``.  Only the content branches Messenger
uses for thread settings are given semantic meaning here (chat theme, nickname,
quick reaction, and their XMAT variants); anything else yields ``None``.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from google.protobuf.message import DecodeError

from .armadillo.proto.waArmadilloBackupMessage import WAArmadilloBackupMessage_pb2 as backup_pb2
from .armadillo.proto.waArmadilloMiTransportAdminMessage import (
    WAArmadilloMiTransportAdminMessage_pb2 as admin_pb2,
)

__all__ = [
    "AdminMessage",
    "AdminTheme",
    "decode_backup_message",
    "admin_from_mailbox_entry",
    "ADMIN_KIND_NICKNAME",
    "ADMIN_KIND_THEME",
    "ADMIN_KIND_QUICK_REACTION",
]

ADMIN_KIND_NICKNAME = "nickname"
ADMIN_KIND_THEME = "theme"
ADMIN_KIND_QUICK_REACTION = "quick_reaction"

@dataclass(frozen=True, slots=True)
class AdminTheme:
    """A theme change, as carried by either theme variant."""

    theme_id: Optional[str] = None
    theme_color: Optional[str] = None
    gradient: tuple[str, ...] = ()
    should_show_icon: Optional[bool] = None
    theme_type: Optional[int] = None
    accessibility_label: Optional[str] = None
    theme_name: Optional[str] = None
    theme_emoji: Optional[str] = None

    def to_json(self) -> dict:
        return {
            "theme_id": self.theme_id,
            "theme_color": self.theme_color,
            "gradient": list(self.gradient),
            "should_show_icon": self.should_show_icon,
            "theme_type": self.theme_type,
            "accessibility_label": self.accessibility_label,
            "theme_name": self.theme_name,
            "theme_emoji": self.theme_emoji,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "AdminTheme":
        return cls(
            theme_id=data.get("theme_id"),
            theme_color=data.get("theme_color"),
            gradient=tuple(data.get("gradient") or ()),
            should_show_icon=data.get("should_show_icon"),
            theme_type=data.get("theme_type"),
            accessibility_label=data.get("accessibility_label"),
            theme_name=data.get("theme_name"),
            theme_emoji=data.get("theme_emoji"),
        )

@dataclass(frozen=True, slots=True)
class AdminMessage:
    """One decoded admin message."""

    kind: str
    """``"nickname"``, ``"theme"`` or ``"quick_reaction"``."""

    thread_key: Optional[int] = None
    """The thread the change applies to (from the mailbox envelope)."""

    sender_id: Optional[str] = None
    """Who made the change (``BackupMessage.metadata.senderId``)."""

    message_id: Optional[str] = None
    """The admin message id (``BackupMessage.metadata.messageId``)."""

    timestamp_ms: Optional[int] = None

    # nickname
    participant_id: Optional[int] = None
    nickname: Optional[str] = None

    # theme
    theme: Optional[AdminTheme] = None

    # quick reaction
    quick_reaction: Optional[str] = None
    instruction_key_id: Optional[str] = None

    raw_field: Optional[str] = None
    """The ``MiTransportAdminMessage`` branch that produced this message."""

    def to_json(self) -> dict:
        return {
            "kind": self.kind,
            "thread_key": self.thread_key,
            "sender_id": self.sender_id,
            "message_id": self.message_id,
            "timestamp_ms": self.timestamp_ms,
            "participant_id": self.participant_id,
            "nickname": self.nickname,
            "theme": self.theme.to_json() if self.theme is not None else None,
            "quick_reaction": self.quick_reaction,
            "instruction_key_id": self.instruction_key_id,
            "raw_field": self.raw_field,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "AdminMessage":
        theme = data.get("theme")
        return cls(
            kind=data.get("kind") or "",
            thread_key=data.get("thread_key"),
            sender_id=data.get("sender_id"),
            message_id=data.get("message_id"),
            timestamp_ms=data.get("timestamp_ms"),
            participant_id=data.get("participant_id"),
            nickname=data.get("nickname"),
            theme=AdminTheme.from_json(theme) if isinstance(theme, dict) else None,
            quick_reaction=data.get("quick_reaction"),
            instruction_key_id=data.get("instruction_key_id"),
            raw_field=data.get("raw_field"),
        )

    def describe(self, *, own_user_id: Optional[str] = None, names: Optional[Mapping[str, str]] = None) -> str:
        """Render the bubble text the app shows for this change.

        ``own_user_id`` turns "X changed …" into "You changed …" for the
        client's own actions; ``names`` optionally resolves participant ids to
        display names.
        """
        actor = self._who(self.sender_id, own_user_id, names)
        if self.kind == ADMIN_KIND_NICKNAME:
            target = self._who(
                str(self.participant_id) if self.participant_id is not None else None,
                own_user_id, names,
            )
            possessive = "your" if target == "You" else f"{target}'s"
            if self.nickname:
                return f"{actor} set {possessive} nickname to {self.nickname}"
            return f"{actor} removed {possessive} nickname"
        if self.kind == ADMIN_KIND_THEME:
            theme = self.theme
            label = (theme.theme_name if theme and theme.theme_name else None) or (
                theme.accessibility_label if theme else None
            )
            emoji = theme.theme_emoji if theme else None
            if label:
                return f"{actor} changed the theme to {label}" + (f" {emoji}" if emoji else "")
            return f"{actor} changed the theme"
        if self.kind == ADMIN_KIND_QUICK_REACTION:
            if self.quick_reaction:
                return f"{actor} changed the quick reaction to {self.quick_reaction}"
            return f"{actor} removed the quick reaction"
        return f"{actor} changed the thread settings"

    @staticmethod
    def _who(
        user_id: Optional[str],
        own_user_id: Optional[str],
        names: Optional[Mapping[str, str]],
    ) -> str:
        if user_id is None:
            return "Someone"
        if own_user_id is not None and str(user_id) == str(own_user_id):
            return "You"
        if names and str(user_id) in names:
            return names[str(user_id)]
        return f"User {user_id}"

# -- decoding ------------------------------------------------------------

def _opt_str(message, name: str) -> Optional[str]:
    """Return the field's value when it is present, else ``None``."""
    return getattr(message, name) if message.HasField(name) else None

def _opt_int(message, name: str) -> Optional[int]:
    return int(getattr(message, name)) if message.HasField(name) else None

def _as_int(value: Optional[str]) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None

def _theme_from_chat_theme_changed(
    theme: "admin_pb2.MiTransportAdminMessage.ChatThemeChanged",
) -> AdminTheme:
    return AdminTheme(
        theme_name=_opt_str(theme, "themeName"),
        theme_emoji=_opt_str(theme, "themeEmoji"),
        theme_type=_opt_int(theme, "themeType"),
    )

def _theme_from_xmat(theme: "admin_pb2.MiTransportAdminMessage.XmatThemeColor") -> AdminTheme:
    icon = _opt_int(theme, "shouldShowIcon")
    return AdminTheme(
        theme_id=_opt_str(theme, "themeID"),
        theme_color=_opt_str(theme, "themeColor"),
        gradient=tuple(theme.gradient),
        should_show_icon=None if icon is None else bool(icon),
        theme_type=_opt_int(theme, "themeType"),
        accessibility_label=_opt_str(theme, "accessibilityLabel"),
        theme_name=_opt_str(theme, "themeNameWithSubtitle"),
        theme_emoji=_opt_str(theme, "themeEmoji"),
    )

def _decode_admin_payload(payload: bytes) -> Optional[AdminMessage]:
    message = admin_pb2.MiTransportAdminMessage()
    try:
        message.ParseFromString(payload)
    except DecodeError:
        return None

    branch = message.WhichOneof("content")
    if branch is None:
        return None

    if branch == "nicknameChanged":
        changed = message.nicknameChanged
        participant = _as_int(_opt_str(changed, "targetUserID"))
        return AdminMessage(
            kind=ADMIN_KIND_NICKNAME,
            participant_id=participant,
            nickname=_opt_str(changed, "nickname"),
            raw_field=branch,
        )
    if branch == "xmatThreadNickname":
        changed = message.xmatThreadNickname
        return AdminMessage(
            kind=ADMIN_KIND_NICKNAME,
            participant_id=_opt_int(changed, "participantID"),
            nickname=_opt_str(changed, "nickname"),
            raw_field=branch,
        )

    if branch == "chatThemeChanged":
        return AdminMessage(
            kind=ADMIN_KIND_THEME,
            theme=_theme_from_chat_theme_changed(message.chatThemeChanged),
            raw_field=branch,
        )
    if branch == "xmatThemeColor":
        return AdminMessage(
            kind=ADMIN_KIND_THEME,
            theme=_theme_from_xmat(message.xmatThemeColor),
            raw_field=branch,
        )

    if branch == "quickReactionChanged":
        changed = message.quickReactionChanged
        return AdminMessage(
            kind=ADMIN_KIND_QUICK_REACTION,
            quick_reaction=_opt_str(changed, "emojiName"),
            raw_field=branch,
        )
    if branch == "xmatThreadQuickReaction":
        changed = message.xmatThreadQuickReaction
        return AdminMessage(
            kind=ADMIN_KIND_QUICK_REACTION,
            quick_reaction=_opt_str(changed, "threadQuickReactionEmoji"),
            instruction_key_id=_opt_str(changed, "threadQuickReactionInstructionKeyID"),
            raw_field=branch,
        )

    # Other branches (pins, membership, disappearing settings, …) are not
    # thread-setting bubbles; leave them for the callers to ignore.
    return None

def decode_backup_message(raw: bytes) -> Optional[AdminMessage]:
    """Decode a ``BackupMessage`` protobuf into an :class:`AdminMessage`.

    Returns ``None`` when the message carries no admin branch this module
    understands (a normal message, a transport event, a poll update, …).
    """
    backup = backup_pb2.BackupMessage()
    try:
        backup.ParseFromString(raw)
    except DecodeError:
        return None

    if backup.WhichOneof("payload") != "miTransportAdminMessage":
        return None
    subprotocol = backup.miTransportAdminMessage
    if not subprotocol.HasField("payload"):
        return None

    admin = _decode_admin_payload(subprotocol.payload)
    if admin is None:
        return None

    metadata = backup.metadata if backup.HasField("metadata") else None
    return AdminMessage(
        kind=admin.kind,
        sender_id=_opt_str(metadata, "senderID") if metadata is not None else None,
        message_id=_opt_str(metadata, "messageID") if metadata is not None else None,
        timestamp_ms=_opt_int(metadata, "timestampMS") if metadata is not None else None,
        participant_id=admin.participant_id,
        nickname=admin.nickname,
        theme=admin.theme,
        quick_reaction=admin.quick_reaction,
        instruction_key_id=admin.instruction_key_id,
        raw_field=admin.raw_field,
    )

def admin_from_mailbox_entry(entry: dict) -> Optional[AdminMessage]:
    """Decode the admin message carried by one mailbox payload entry.

    Accepts an ``FBGenericMessageMessagingPayload`` entry and reads
    ``message.content.protobuf_stanzas.top_level_protobuf_unencrypted``.
    Returns ``None`` for anything else.
    """
    if entry.get("__typename") != "FBGenericMessageMessagingPayload":
        return None
    message = entry.get("message") or {}
    content = message.get("content") or {}
    stanzas = content.get("protobuf_stanzas") or {}
    unencrypted = stanzas.get("top_level_protobuf_unencrypted")
    if not isinstance(unencrypted, dict):
        return None
    encoded = unencrypted.get("unencrypted_protobuf")
    if not isinstance(encoded, str) or not encoded:
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        return None
    admin = decode_backup_message(raw)
    if admin is None:
        return None
    thread_key = entry.get("thread_key")
    try:
        thread_key = int(thread_key) if thread_key is not None else None
    except (TypeError, ValueError):
        thread_key = None
    # The envelope carries ids too; prefer them when the metadata is sparse.
    message_id = admin.message_id
    if message_id is None and isinstance(message.get("id"), str):
        message_id = message["id"]
    return AdminMessage(
        kind=admin.kind,
        thread_key=thread_key,
        sender_id=admin.sender_id,
        message_id=message_id,
        timestamp_ms=admin.timestamp_ms,
        participant_id=admin.participant_id,
        nickname=admin.nickname,
        theme=admin.theme,
        quick_reaction=admin.quick_reaction,
        instruction_key_id=admin.instruction_key_id,
        raw_field=admin.raw_field,
    )
