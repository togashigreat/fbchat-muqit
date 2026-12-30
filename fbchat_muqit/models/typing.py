"""Canonical typing notification model."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from msgspec import Struct

from .enums import TypingState

__all__ = ["Typing"]


class Typing(Struct, frozen=True, eq=True):
    """A peer started or stopped typing."""

    sender_id: str
    """The user whose typing state changed."""
    state: TypingState = TypingState.STARTED
    """What the notification reported."""
    thread_id: str = ""
    """The thread where the user is typing."""
    timestamp: Optional[datetime] = None
    """When the notification occurred, in UTC, when known."""
    is_e2ee: bool = False
    """True when this notification came from the encrypted transport."""

    def __post_init__(self) -> None:
        if not isinstance(self.sender_id, str):
            raise TypeError("sender_id must be a str")
        if not isinstance(self.state, TypingState):
            raise TypeError("state must be a TypingState")
        if not isinstance(self.thread_id, str):
            raise TypeError("thread_id must be a str")
        if self.timestamp is not None and not isinstance(self.timestamp, datetime):
            raise TypeError("timestamp must be a datetime or None")
        if not isinstance(self.is_e2ee, bool):
            raise TypeError("is_e2ee must be a bool")

    @property
    def is_typing(self) -> bool:
        return self.state is TypingState.STARTED

    @property
    def user_id(self) -> str:
        return self.sender_id
