"""Canonical public models for ordinary and end-to-end encrypted Messenger."""

from .thread import Thread, ThreadFolder, ThreadType
from .user import User
from .action_result import ActionResult

from .enums import (
    ChatState,
    E2EESignalType,
    MessageProvenance,
    Reaction,
    TextSize,
    TypingState,
    UndecryptableReason,
)
from .media import MediaDescriptor, ThumbnailDescriptor
from .attachment import (
    Attachment,
    AttachmentType,
    AudioAttachment,
    ContactAttachment,
    Dimension,
    ExternalAttachment,
    FileAttachment,
    GifAttachment,
    GroupInfo,
    Image,
    ImageAttachment,
    LocationAttachment,
    Media,
    Post,
    PostAttachment,
    ProductAttachment,
    ProfileAttachment,
    ReelAttachment,
    SharedAttachment,
    StickerAttachment,
    UnsupportedAttachment,
    VideoAttachment,
    Author,
)
from .thread_actions import (
    ApprovalMode,
    ApprovalQueue,
    AdminAdded,
    AdminRemoved,
    ApprovedUser,
    ChangeViwerStatus,
    ForcedFetch,
    JoinableMode,
    MuteThread,
    ParticipantLeft,
    ParticipantsAdded,
    ThreadAction,
    ThreadDelete,
    ThreadEmoji,
    ThreadFolderMove,
    ThreadMagicWord,
    ThreadMessagePin,
    ThreadMessageSharing,
    ThreadMessageUnPin,
    ThreadMuteSettings,
    ThreadName,
    ThreadNickname,
    ThreadTheme,
    addedParticipant,
)
from .typing import Typing
from .timestamps import (
    DeliveryReceipt,
    MarkFolderSeen,
    MarkRead,
    MarkUnread,
    ReadReceipt,
)
from .events import (
    EditEvent,
    MessageReaction,
    MessageRemove,
    MessageUnsend,
    UndecryptableEvent,
)
from .message import (
    E2EEMetadata,
    Mention,
    Mentions,
    Message,
    MessageType,
    QuotedMessage,
)
from .actions import (
    AnyAction,
    EditAction,
    MessageAction,
    ReactionAction,
    RevokeAction,
)
from .messagesData import MessageData
from .notifications import (
    FriendRequestState,
    PageNotification,
    PokeNotification,
    friendRequestList,
    friendUpdated,
)
from .presence import Presence, UserStatus
from .themes import AlternativeTheme, Asset, Theme
from .stickers import Sticker, StickerPack
from .mqtt_response.search_message import MessageSearchResult, MessageSearchStatus

__all__ = [
    # Thread related
    "ThreadType",
    "ThreadFolder",
    "Thread",
    # User
    "User",
    # Enums
    "ChatState",
    "E2EESignalType",
    "MessageProvenance",
    "Reaction",
    "TextSize",
    "TypingState",
    "UndecryptableReason",
    # Attachments and media
    "Attachment",
    "AttachmentType",
    "ImageAttachment",
    "VideoAttachment",
    "GifAttachment",
    "StickerAttachment",
    "AudioAttachment",
    "FileAttachment",
    "LocationAttachment",
    "PostAttachment",
    "SharedAttachment",
    "ReelAttachment",
    "ProfileAttachment",
    "ProductAttachment",
    "ExternalAttachment",
    "ContactAttachment",
    "UnsupportedAttachment",
    "Post",
    "Author",
    "GroupInfo",
    "Media",
    "Image",
    "Dimension",
    "MediaDescriptor",
    "ThumbnailDescriptor",
    # Thread Actions
    "ApprovalMode",
    "ApprovalQueue",
    "AdminAdded",
    "AdminRemoved",
    "ApprovedUser",
    "addedParticipant",
    "ChangeViwerStatus",
    "JoinableMode",
    "ParticipantsAdded",
    "ParticipantLeft",
    "ThreadAction",
    "ThreadDelete",
    "ThreadEmoji",
    "ThreadFolderMove",
    "ThreadMagicWord",
    "ThreadMessagePin",
    "ThreadMessageUnPin",
    "ThreadMessageSharing",
    "ThreadMuteSettings",
    "ThreadName",
    "ThreadNickname",
    "ThreadTheme",
    "MuteThread",
    "ForcedFetch",
    # Typing
    "Typing",
    # Receipts and thread watermark events
    "ReadReceipt",
    "DeliveryReceipt",
    "MarkFolderSeen",
    "MarkRead",
    "MarkUnread",
    # Messages and events
    "Message",
    "MessageType",
    "Mention",
    "Mentions",
    "QuotedMessage",
    "E2EEMetadata",
    "MessageReaction",
    "MessageUnsend",
    "MessageRemove",
    "EditEvent",
    "UndecryptableEvent",
    "MessageData",
    "ActionResult",
    # Outbound E2EE action models
    "MessageAction",
    "ReactionAction",
    "EditAction",
    "RevokeAction",
    "AnyAction",
    # Notifications
    "PokeNotification",
    "PageNotification",
    "FriendRequestState",
    "friendUpdated",
    "friendRequestList",
    # Presence
    "Presence",
    "UserStatus",
    # Themes
    "Theme",
    "AlternativeTheme",
    "Asset",
    # Stickers
    "Sticker",
    "StickerPack",
    # Responses
    "MessageSearchStatus",
    "MessageSearchResult",
]

__title__ = "fbchat-muqit"
__version__ = "1.2.3"
__description__ = "A powerful Facebook Messenger Chat API to interact with Facebook and Messenger. Easy to use fast and efficient library"

__copyright__ = "Copyright 2024 by Muhammad MuQiT"

__license__ = "GPL-V3.0"

__author__ = "Muhammad MuQiT"
__email__ = "togashiyuuta1111@gmail.com"
