from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum
from typing import List, Optional, Tuple

from msgspec import Struct, field

from .attachment import (
    Attachment,
    AudioAttachment,
    ContactAttachment,
    ExternalAttachment,
    FileAttachment,
    GifAttachment,
    ImageAttachment,
    LocationAttachment,
    PostAttachment,
    ProductAttachment,
    ProfileAttachment,
    ReelAttachment,
    SharedAttachment,
    StickerAttachment,
    UnsupportedAttachment,
    VideoAttachment,
)
from .enums import E2EESignalType, Reaction, TextSize
from .events import MessageReaction
from .thread import ThreadFolder, ThreadType

_ATTACHMENT_TYPES = (
    ImageAttachment,
    VideoAttachment,
    GifAttachment,
    StickerAttachment,
    FileAttachment,
    AudioAttachment,
    LocationAttachment,
    PostAttachment,
    SharedAttachment,
    ReelAttachment,
    ProfileAttachment,
    ExternalAttachment,
    ProductAttachment,
    ContactAttachment,
    UnsupportedAttachment,
)


class MessageType(Enum):
    """Types of messages that can be received."""

    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    GIF = "animated_image"
    EMOJI = "emoji"
    STICKER = "sticker"
    FILE = "file"
    LOCATION = "location"
    CONTACT = "contact"
    FACEBOOK_POST = "post"
    FACEBOOK_PROFILE = "profile"
    FACEBOOK_REEL = "reel"
    FACEBOOK_PRODUCT = "product"
    FACEBOOK_STORY = "story"
    FACEBOOK_GAME = "game"
    # external URL is any URL unrelated to Facebook or Messenger
    EXTERNAL_URL = "external_url"
    UNSUPPORTED = "unsupported"

    POLL_CREATED = "poll_created"
    POLL_VOTED = "poll_voted"
    MESSAGE_PINNED = "message_pinned"
    MESSAGE_UNSENT = "message_unsent"
    MESSAGE_REPLY = "message_reply"
    MESSAGE_REACTION = "message_reaction"
    ADMIN_TEXT = "admin_text"


class Mention(Struct, frozen=True, eq=True):
    """A user mention in a message, shared by both transports."""

    user_id: str = field(name="i")
    """The id of the user to mention."""
    offset: int = field(name="o")
    """The index in the message text where the mention starts."""
    length: int = field(name="l")
    """Length of the mentioned text."""
    name: Optional[str] = None
    """User's display name, when available."""
    mention_type: Optional[str] = None
    """Transport-specific mention kind, such as ``"PROFILE"``."""


class Mentions(Struct, frozen=True, eq=True):
    """Mention one or multiple users when sending an ordinary message."""

    users: Optional[List[Mention]] = None

    def _to_payload(self) -> dict:
        if not self.users:
            return {}
        ids = [m.user_id for m in self.users]
        offsets = [str(m.offset) for m in self.users]
        lengths = [str(m.length) for m in self.users]
        types = ["p"] * len(self.users)
        return {
            "mention_ids": ",".join(ids),
            "mention_offsets": ",".join(offsets),
            "mention_lengths": ",".join(lengths),
            "mention_types": ",".join(types),
        }

    @classmethod
    def from_text(cls, text: str, users: List[tuple]) -> Mentions:
        mentions = []
        for user_id, name in users:
            offset = text.find(name)
            if offset == -1:
                raise ValueError(f"Name '{name}' not found in text")
            mentions.append(
                Mention(user_id=user_id, name=name, offset=offset, length=len(name))
            )
        return cls(mentions)


class E2EEMetadata(Struct, frozen=True, eq=True):
    """Coherent metadata that exists only on the encrypted transport.

    It is nested on :class:`Message` as ``e2ee_metadata`` rather than flattening
    transport-specific fields onto every ordinary message.
    """

    sender_device: int = 0
    """The sender's device id, as carried on the sender JID."""
    signal_type: E2EESignalType = E2EESignalType.MSG
    """Whether the stanza arrived as ``msg`` or ``pkmsg``."""
    text_size: Optional[TextSize] = None
    """The text size selected by the sender, when present."""
    is_forwarded: bool = False
    """True when the sender marked the message as forwarded."""
    forwarding_score: int = 0
    """How many times the message was forwarded, when tracked."""
    expires_in: Optional[int] = None
    """Disappearing-message lifetime in seconds, or ``None``."""

    def __post_init__(self) -> None:
        if isinstance(self.sender_device, bool) or not isinstance(
            self.sender_device, int
        ):
            raise TypeError("sender_device must be an int")
        if self.sender_device < 0:
            raise ValueError("sender_device must be non-negative")
        if not isinstance(self.signal_type, E2EESignalType):
            raise TypeError("signal_type must be an E2EESignalType")
        if self.text_size is not None and not isinstance(self.text_size, TextSize):
            raise TypeError("text_size must be a TextSize or None")
        if not isinstance(self.is_forwarded, bool):
            raise TypeError("is_forwarded must be a bool")
        if isinstance(self.forwarding_score, bool) or not isinstance(
            self.forwarding_score, int
        ):
            raise TypeError("forwarding_score must be an int")
        if self.forwarding_score < 0:
            raise ValueError("forwarding_score must be non-negative")
        if self.expires_in is not None:
            if isinstance(self.expires_in, bool) or not isinstance(
                self.expires_in, int
            ):
                raise TypeError("expires_in must be an int or None")
            if self.expires_in <= 0:
                raise ValueError("expires_in must be positive or None")


class QuotedMessage(Struct, frozen=True, eq=True):
    """A minimal reference to the message a reply quotes.

    Encrypted replies carry only a reference (id and author).  Ordinary history
    may also include the full quoted message, which is retained in
    :attr:`message`; both transports use this same representation.
    """

    message_id: str
    """The quoted message's id."""
    sender_id: Optional[str] = None
    """The quoted message's author, when known."""
    thread_id: Optional[str] = None
    """The quoted message's thread, when different or stated."""
    message_type: Optional[MessageType] = None
    """The quoted content's type, when known."""
    text: Optional[str] = None
    """The quoted text, when embedded or available."""
    message: Optional["Message"] = None
    """The full quoted message when the transport supplied it."""

    def __post_init__(self) -> None:
        if not isinstance(self.message_id, str) or not self.message_id:
            raise ValueError("message_id must be a non-empty str")
        for name in ("sender_id", "thread_id", "text"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be a str or None")
        if self.message_type is not None and not isinstance(
            self.message_type, MessageType
        ):
            raise TypeError("message_type must be a MessageType or None")
        if self.message is not None and not isinstance(self.message, Message):
            raise TypeError("message must be a Message or None")


class Message(Struct, frozen=True, eq=True):
    """A Messenger message, ordinary or end-to-end encrypted.

    Both transports produce this one public model.  Use :attr:`is_e2ee` to tell
    them apart; transport-specific encrypted details live in
    :attr:`e2ee_metadata`, and encrypted attachments carry a
    :class:`~fbchat_muqit.models.media.MediaDescriptor` in ``attachment.media``.
    """

    id: str
    """Id of the message."""
    thread_id: str
    """The thread the message was sent to."""
    sender_id: str
    """The message sender's user id."""
    text: Optional[str] = None
    """The message text, or a media caption/title when one was included."""
    timestamp: Optional[datetime] = None
    """When the message was sent, in UTC, when known."""
    thread_type: ThreadType = ThreadType.UNKNOWN
    """Type of the thread (user, group, page, etc.)."""
    thread_folder: ThreadFolder = ThreadFolder.INBOX
    """The thread's folder location (inbox, archive, E2EE, etc.)."""
    message_type: MessageType = MessageType.TEXT
    """Type of message (text, image, video, etc.)."""
    mentions: Tuple[Mention, ...] = ()
    """Users mentioned in the message."""
    attachments: Tuple[Attachment, ...] = ()
    """Image, video, audio, file, sticker, location, contact, or other attachments."""
    reaction: Tuple[MessageReaction, ...] = ()
    """Reactions currently attached to the message, when the history provides them."""
    thread_participants: Optional[Tuple[str, ...]] = None
    """Users in the thread, when known."""
    replied_to: Optional[QuotedMessage] = None
    """The message this one replies to, when it is a reply."""
    can_unsend: bool = False
    """Whether the current client can unsend the message."""
    unsent: bool = False
    """Whether the message has been unsent for everyone."""
    is_e2ee: bool = False
    """True when this message arrived through the encrypted transport."""
    e2ee_metadata: Optional[E2EEMetadata] = None
    """Encrypted-transport metadata; ``None`` for ordinary messages."""

    def __post_init__(self) -> None:
        for name in ("id", "thread_id", "sender_id"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be a str")
        if self.text is not None and not isinstance(self.text, str):
            raise TypeError("text must be a str or None")
        if self.timestamp is not None and not isinstance(self.timestamp, datetime):
            raise TypeError("timestamp must be a datetime or None")
        if not isinstance(self.thread_type, ThreadType):
            raise TypeError("thread_type must be a ThreadType")
        if not isinstance(self.thread_folder, ThreadFolder):
            raise TypeError("thread_folder must be a ThreadFolder")
        if not isinstance(self.message_type, MessageType):
            raise TypeError("message_type must be a MessageType")

        if self.mentions is None:
            object.__setattr__(self, "mentions", ())
        elif not isinstance(self.mentions, tuple):
            object.__setattr__(self, "mentions", tuple(self.mentions))
        if not all(isinstance(item, Mention) for item in self.mentions):
            raise TypeError("mentions must contain Mention values")

        if self.attachments is None:
            object.__setattr__(self, "attachments", ())
        elif not isinstance(self.attachments, tuple):
            object.__setattr__(self, "attachments", tuple(self.attachments))
        if not all(isinstance(item, _ATTACHMENT_TYPES) for item in self.attachments):
            raise TypeError("attachments must contain attachment values")

        if self.reaction is None:
            object.__setattr__(self, "reaction", ())
        elif not isinstance(self.reaction, tuple):
            object.__setattr__(self, "reaction", tuple(self.reaction))
        if not all(isinstance(item, MessageReaction) for item in self.reaction):
            raise TypeError("reaction must contain MessageReaction values")

        if self.thread_participants is not None:
            if not isinstance(self.thread_participants, tuple):
                object.__setattr__(
                    self, "thread_participants", tuple(self.thread_participants)
                )
            object.__setattr__(
                self,
                "thread_participants",
                tuple(str(value) for value in self.thread_participants),
            )

        if self.replied_to is not None and not isinstance(
            self.replied_to, QuotedMessage
        ):
            raise TypeError("replied_to must be a QuotedMessage or None")
        for name in ("can_unsend", "unsent", "is_e2ee"):
            if not isinstance(getattr(self, name), bool):
                raise TypeError(f"{name} must be a bool")
        if self.e2ee_metadata is not None and not isinstance(
            self.e2ee_metadata, E2EEMetadata
        ):
            raise TypeError("e2ee_metadata must be an E2EEMetadata or None")

    @property
    def message_id(self) -> str:
        return self.id

    @property
    def body(self) -> str | None:
        if self.text is not None:
            return self.text
        return None

    @property
    def replied_to_message_id(self) -> Optional[str]:
        return self.replied_to.message_id if self.replied_to is not None else None

    @property
    def replied_to_message(self) -> Optional["Message"]:
        return self.replied_to.message if self.replied_to is not None else None

    @property
    def expires_at(self) -> Optional[datetime]:
        """When this message disappears, or ``None`` when not disappearing."""
        expires_in = (
            self.e2ee_metadata.expires_in
            if self.e2ee_metadata is not None
            else None
        )
        if expires_in is None or self.timestamp is None:
            return None
        return self.timestamp + timedelta(seconds=expires_in)
