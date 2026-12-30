"""Canonical public message-event models for both transports."""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Tuple

from msgspec import Struct
from .enums import (
    E2EESignalType,
    Reaction,
    TypingState,
    UndecryptableReason,
)

__all__ = [
    "EditEvent",
    "MessageReaction",
    "MessageRemove",
    "MessageUnsend",
    "UndecryptableEvent",
]


def _require_str(value: object, name: str, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    if not allow_empty and not value:
        raise ValueError(f"{name} must be non-empty")


def _require_timestamp(value: object, name: str = "timestamp") -> None:
    if value is not None and not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime or None")


class MessageReaction(Struct, frozen=True, eq=True):
    """A reaction on a message, as an event or embedded message summary.

    The reactor is :attr:`sender_id` and the target is :attr:`message_id`;
    removal is represented by :attr:`removed` (the emoji is empty).  Both
    ordinary MQTT reactions and encrypted application reactions normalize to
    this model.
    """

    thread_id: str
    """The conversation the message belongs to."""
    sender_id: str
    """The user who reacted (the reactor)."""
    message_id: str
    """The id of the message that was reacted to."""
    emoji: str = ""
    """The reaction text; empty when removed."""
    removed: bool = False
    """True when this event removes the sender's reaction."""
    timestamp: Optional[datetime] = None
    """When the reaction happened, in UTC, when known."""
    target_sender_id: Optional[str] = None
    """The author of the target message, when the transport supplies it."""
    is_e2ee: bool = False
    """True when this reaction came from the encrypted transport."""

    def __post_init__(self) -> None:
        _require_str(self.thread_id, "thread_id")
        _require_str(self.sender_id, "sender_id")
        _require_str(self.message_id, "message_id")
        if not isinstance(self.emoji, str):
            raise TypeError("emoji must be a str")
        if not isinstance(self.removed, bool):
            raise TypeError("removed must be a bool")
        if self.removed and self.emoji:
            raise ValueError("a removed reaction must not carry an emoji")
        _require_timestamp(self.timestamp)
        if self.target_sender_id is not None and not isinstance(
            self.target_sender_id, str
        ):
            raise TypeError("target_sender_id must be a str or None")
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")

    @property
    def id(self) -> str:
        return self.message_id

    @property
    def target_message_id(self) -> str:
        return self.message_id

    @property
    def reaction(self) -> str:
        return self.emoji

    @property
    def reactor(self) -> str:
        return self.sender_id

    @property
    def reaction_type(self) -> Reaction:
        return Reaction.REMOVED if self.removed else Reaction.ADDED


class MessageUnsend(Struct, frozen=True, eq=True):
    """A message was unsent (revoked) for everyone."""

    thread_id: str
    """The conversation the target belongs to."""
    sender_id: str
    """The user who unsent the message."""
    message_id: str
    """The id of the message that was unsent."""
    timestamp: Optional[datetime] = None
    """When the message was unsent, in UTC, when known."""
    is_e2ee: bool = False
    """True when this event came from the encrypted transport."""

    def __post_init__(self) -> None:
        _require_str(self.thread_id, "thread_id")
        _require_str(self.sender_id, "sender_id")
        _require_str(self.message_id, "message_id")
        _require_timestamp(self.timestamp)
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")

    @property
    def id(self) -> str:
        return self.message_id

    @property
    def target_message_id(self) -> str:
        return self.message_id


class EditEvent(Struct, frozen=True, eq=True):
    """A message was edited."""

    thread_id: str
    """The conversation the target belongs to."""
    sender_id: str
    """The user who edited the message."""
    message_id: str
    """The id of the message that was edited."""
    new_text: str
    """The replacement text."""
    timestamp: Optional[datetime] = None
    """When the edit happened, in UTC, when known."""
    is_e2ee: bool = False
    """True when this event came from the encrypted transport."""

    def __post_init__(self) -> None:
        _require_str(self.thread_id, "thread_id")
        _require_str(self.sender_id, "sender_id")
        _require_str(self.message_id, "message_id")
        if not isinstance(self.new_text, str):
            raise TypeError("new_text must be a str")
        _require_timestamp(self.timestamp)
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")

    @property
    def id(self) -> str:
        return self.message_id

    @property
    def target_message_id(self) -> str:
        return self.message_id


class UndecryptableEvent(Struct, frozen=True, eq=True):
    """An inbound encrypted stanza could not be turned into a message.

    This has no ordinary-Messenger equivalent and remains an E2EE-specific
    event.  ``error`` is the exception class name, never a traceback or key
    material.
    """

    thread_id: str
    """The conversation, or ``""`` when the stanza had no usable sender."""
    sender_id: str
    """The sender, or ``""`` when unknown."""
    timestamp: Optional[datetime] = None
    """When the stanza was sent, in UTC, when known."""
    message_id: Optional[str] = None
    """The stanza id, when it carried one."""
    reason: UndecryptableReason = UndecryptableReason.DECRYPT_FAILED
    """Why the stanza could not be interpreted."""
    signal_type: Optional[E2EESignalType] = None
    """The ``<enc>`` type, when one was recognised before the failure."""
    error: Optional[str] = None
    """The exception class name of the failure, when available."""
    retry_count: Optional[int] = None
    """The retry count sent with the retry receipt, or ``None``."""
    is_e2ee: bool = True
    """Always true; kept explicit because this event has no ordinary form."""

    def __post_init__(self) -> None:
        _require_str(self.thread_id, "thread_id", allow_empty=True)
        _require_str(self.sender_id, "sender_id", allow_empty=True)
        _require_timestamp(self.timestamp)
        if self.message_id is not None and not isinstance(self.message_id, str):
            raise TypeError("message_id must be a str or None")
        if not isinstance(self.reason, UndecryptableReason):
            raise TypeError("reason must be an UndecryptableReason")
        if self.signal_type is not None and not isinstance(
            self.signal_type, E2EESignalType
        ):
            raise TypeError("signal_type must be an E2EESignalType or None")
        if self.error is not None and not isinstance(self.error, str):
            raise TypeError("error must be a str or None")
        if self.retry_count is not None:
            if isinstance(self.retry_count, bool) or not isinstance(
                self.retry_count, int
            ):
                raise TypeError("retry_count must be an int or None")
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")


class MessageRemove(Struct, frozen=True, eq=True):
    """A client-side message removal for the current user only."""

    thread_id: str
    """The thread the messages belong to."""
    ids: Tuple[str, ...] = ()
    """The deleted message ids."""
    is_e2ee: bool = False
    """True when this event came from the encrypted transport."""

    def __post_init__(self) -> None:
        if not isinstance(self.thread_id, str):
            raise TypeError("thread_id must be a str")
        if not isinstance(self.ids, tuple):
            object.__setattr__(self, "ids", tuple(self.ids))
        if not all(isinstance(value, str) for value in self.ids):
            raise TypeError("ids must contain strings")
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")
