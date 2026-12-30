"""Outbound E2EE action models.

An action is a request from the caller — react, edit, revoke — expressed as
data.  It is not an event (events are what arrived) and not a message.
"""
from __future__ import annotations

from msgspec import Struct

from .enums import MessageProvenance

__all__ = [
    "AnyAction",
    "EditAction",
    "MessageAction",
    "ReactionAction",
    "RevokeAction",
]


class MessageAction(Struct, frozen=True):
    """Common fields for an action on one message."""

    thread_id: str
    """The conversation the target belongs to."""

    target_message_id: str
    """The id of the message being acted on."""

    provenance: MessageProvenance = MessageProvenance.E2EE
    """Where the target came from.  Decides the transport, not the thread."""

    from_me: bool = False
    """Whether *we* sent the target."""

    def __post_init__(self) -> None:
        for name in ("thread_id", "target_message_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty str")
        if not isinstance(self.provenance, MessageProvenance):
            raise TypeError("provenance must be a MessageProvenance")
        if not isinstance(self.from_me, bool):
            raise TypeError("from_me must be a bool")


class ReactionAction(MessageAction):
    """Add or remove a reaction."""

    emoji: str = ""
    removed: bool = False

    def __post_init__(self) -> None:
        MessageAction.__post_init__(self)
        if not isinstance(self.emoji, str):
            raise TypeError("emoji must be a str")
        if not isinstance(self.removed, bool):
            raise TypeError("removed must be a bool")
        if self.removed and self.emoji:
            raise ValueError("a reaction removal must not carry an emoji")
        if not self.removed and not self.emoji:
            raise ValueError("a reaction must carry an emoji")


class EditAction(MessageAction):
    """Replace the text of a message we sent."""

    new_text: str = ""

    def __post_init__(self) -> None:
        MessageAction.__post_init__(self)
        if not isinstance(self.new_text, str):
            raise TypeError("new_text must be a str")


class RevokeAction(MessageAction):
    """Unsend a message for everyone."""

    def __post_init__(self) -> None:
        MessageAction.__post_init__(self)


AnyAction = ReactionAction | EditAction | RevokeAction
