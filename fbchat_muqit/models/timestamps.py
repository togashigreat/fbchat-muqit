"""Public receipt models and ordinary thread-watermark events."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional, Tuple

from msgspec import Struct, field

from .deltas.custom_type import Value
from .thread import ThreadFolder


def utc_from_epoch(value: object) -> Optional[datetime]:
    """Convert a wire timestamp to a timezone-aware UTC datetime.

    Ordinary Messenger payloads use milliseconds in some fields and seconds in
    others; values in the milliseconds range are detected rather than assumed.
    Strings, integers and ``None`` are accepted.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise TypeError("timestamp must be a number, string or None")
    if isinstance(value, str):
        try:
            number = int(value)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise TypeError("timestamp must be a number, string or None") from exc
            return parsed.astimezone(timezone.utc)
    elif isinstance(value, (int, float)):
        number = int(value)
    else:
        raise TypeError("timestamp must be a number, string or None")
    if abs(number) >= 100_000_000_000:
        return datetime.fromtimestamp(number / 1000, tz=timezone.utc)
    return datetime.fromtimestamp(number, tz=timezone.utc)


class ReadReceipt(Struct, frozen=True, eq=True):
    """A peer marked one or more messages as read.

    Ordinary Messenger may only provide a thread-level watermark; encrypted
    receipts name explicit message ids.  Both arrive as this model.
    """

    thread_id: str
    """The conversation the receipt belongs to."""
    sender_id: str
    """The user who read the messages."""
    message_ids: Tuple[str, ...] = ()
    """Message ids covered by the receipt, when the transport names them."""
    timestamp: Optional[datetime] = None
    """When the receipt event occurred, in UTC."""
    watermark_timestamp: Optional[datetime] = None
    """Ordinary thread-level read watermark, when provided."""
    folder: Optional[ThreadFolder] = None
    """Thread folder where the read happened, when provided."""
    is_e2ee: bool = False
    """True when this receipt came from the encrypted transport."""

    def __post_init__(self) -> None:
        for name in ("thread_id", "sender_id"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be a str")
        if not isinstance(self.message_ids, tuple):
            object.__setattr__(self, "message_ids", tuple(self.message_ids))
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")
        for name in ("timestamp", "watermark_timestamp"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, datetime):
                raise TypeError(f"{name} must be a datetime or None")
        if self.folder is not None and not isinstance(self.folder, ThreadFolder):
            raise TypeError("folder must be a ThreadFolder or None")


class DeliveryReceipt(Struct, frozen=True, eq=True):
    """A peer's client received and processed one or more messages."""

    thread_id: str
    """The conversation the receipt belongs to."""
    sender_id: str
    """The user whose client confirmed delivery."""
    message_ids: Tuple[str, ...] = ()
    """Message ids covered by the receipt, when the transport names them."""
    timestamp: Optional[datetime] = None
    """When the receipt event occurred, in UTC."""
    is_e2ee: bool = False
    """True when this receipt came from the encrypted transport."""

    def __post_init__(self) -> None:
        for name in ("thread_id", "sender_id"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be a str")
        if not isinstance(self.message_ids, tuple):
            object.__setattr__(self, "message_ids", tuple(self.message_ids))
        if self.timestamp is not None and not isinstance(self.timestamp, datetime):
            raise TypeError("timestamp must be a datetime or None")
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")


class MarkFolderSeen(Struct, frozen=True, eq=False, tag="MarkFolderSeen", tag_field="class"):
    """Received when folders are marked seen."""

    folders: List[str]
    """Inbox, Archive, Spam, etc."""
    timestamp: str
    """The seen timestamp."""


class MarkRead(Struct, frozen=True, eq=False, tag="MarkRead", tag_field="class"):
    """A thread watermark was marked read."""

    timestamp: str = field(name="actionTimestamp")
    """The action timestamp."""
    thread_ids: List[Value] = field(name="threadKeys")
    """Thread ids marked read."""
    watermark_timestamp: str = field(name="watermarkTimestamp")
    """The seen watermark."""
    folder: Optional[Value] = field(name="folderId", default=None)
    """The thread folder where the event occurred."""


class MarkUnread(Struct, frozen=True, eq=False, tag="MarkUnread", tag_field="class"):
    """A thread was marked unread."""

    timestamp: str = field(name="actionTimestamp")
    """The action timestamp."""
    thread_ids: List[Value] = field(name="threadKeys")
    """Thread ids marked unread."""
