"""Public enumerations shared by ordinary and encrypted Messenger models."""
from __future__ import annotations

from enum import Enum

__all__ = [
    "ChatState",
    "E2EESignalType",
    "MessageProvenance",
    "Reaction",
    "TextSize",
    "TypingState",
    "UndecryptableReason",
]


class Reaction(Enum):
    """Whether a reaction was added or removed."""

    ADDED = 0
    REMOVED = 1


class TextSize(str, Enum):
    """The size a sender chose for a text message."""

    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


class TypingState(str, Enum):
    """The state a typing notification reports."""

    STARTED = "started"
    PAUSED = "paused"
    STOPPED = "stopped"


class ChatState(str, Enum):
    """An outgoing chat-state presence signal.

    ``TYPING`` and ``IDLE`` work on both transports; ``RECORDING_AUDIO`` is
    supported on encrypted threads only.
    """

    TYPING = "typing"
    IDLE = "idle"
    RECORDING_AUDIO = "recording_audio"


class UndecryptableReason(str, Enum):
    """Why an inbound encrypted stanza could not be turned into a message."""

    UNAVAILABLE = "unavailable"
    UNSUPPORTED_STANZA = "unsupported_stanza"
    DECRYPT_FAILED = "decrypt_failed"
    REPLAY = "replay"


class E2EESignalType(str, Enum):
    """The Signal wire type a message arrived (or will be sent) as."""

    MSG = "msg"
    PKMSG = "pkmsg"


class MessageProvenance(str, Enum):
    """Where a message the caller is acting on came from."""

    E2EE = "e2ee"
    REGULAR = "regular"
