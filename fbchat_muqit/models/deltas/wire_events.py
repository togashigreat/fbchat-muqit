"""Internal msgspec wire models for ordinary MQTT event payloads.

These mirror the JSON shapes decoded directly from delta payloads.  The parser
normalizes them into the canonical public event models; they are intentionally
not public.
"""
from __future__ import annotations

from typing import List, Optional

from msgspec import Struct, field

from .custom_type import Value
from ..enums import Reaction


class MessageReactionDelta(Struct, frozen=True, eq=False):
    id: str = field(name="messageId")
    thread_id: Value = field(name="threadKey")
    reactor: int = field(name="userId")
    reacted_message_sender: int = field(name="senderId")
    reaction_type: Reaction = field(name="action")
    reaction: Optional[str] = None
    timestamp: Optional[int] = field(name="reactionTimestamp", default=None)


class MessageUnsendDelta(Struct, frozen=True, eq=False):
    id: str = field(name="messageID")
    thread_id: Value = field(name="threadKey")
    sender_id: int = field(name="senderID")
    timestamp: int = field(name="deletionTimestamp")


class ReadReceiptDelta(Struct, frozen=True, eq=False, tag="ReadReceipt", tag_field="class"):
    timestamp: str = field(name="actionTimestampMs")
    watermark_timestamp: str = field(name="watermarkTimestampMs")
    user_id: str = field(name="actorFbId")
    folder: Value = field(name="folderId")
    thread_id: Value = field(name="threadKey")


class DeliveryReceiptDelta(Struct, frozen=True, eq=False, tag="DeliveryReceipt", tag_field="class"):
    timestamp: int = field(name="deliveredWatermarkTimestampMs")
    message_ids: List[str] = field(name="messageIds")
    thread_id: Value = field(name="threadKey")
    user_id: Value = field(name="actorFbId")


class TypingDelta(Struct, frozen=True, eq=False):
    sender_id: int = field(name="sender_fbid")
    state: int
    thread_id: str = field(name="thread", default="")


class MessageRemoveDelta(Struct, frozen=True, eq=False):
    ids: List[str] = field(name="messageIds")
    thread_id: Value = field(name="threadKey")
