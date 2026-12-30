from .state import State
from .client import Client
from .facebook.client import FacebookClient
from .messenger.client import MessengerClient
from .events.dispatcher import EventType, EventDispatcher, EventCallback
from .exception.errors import (
    FBChatError,
    MessageDeliveryUnknownError,
    MessageNotSentError,
)
from .models import *

__title__ = "fbchat-muqit"
__version__ = "1.2.3"
__description__ = "A powerful Facebook Messenger Chat API to interact with Facebook and Messenger. Easy to use fast and efficient library"

__copyright__ = "Copyright 2024 by Muhammad MuQiT"

__license__ = "GPL-V3.0"

__author__ = "Muhammad MuQiT"
__email__ = "togashiyuuta1111@gmail.com"

__all__ = [
    # Core classes
    "Client",
    "E2EESession",
    "E2EESessionConfig",
    "E2EEError",
    "E2EEAlreadyRunningError",
    "E2EERegistrationError",
    "State",
    "FacebookClient",
    "MessengerClient",
    # Thread related
    "ThreadType",
    "ThreadFolder",
    "Thread",
    # Message actions
    "ActionResult",
    # User
    "User",
    # Attachments
    "Attachment",
    "AttachmentType",
    "ImageAttachment",
    "VideoAttachment",
    "GifAttachment",
    "StickerAttachment",
    "AudioAttachment",
    "FileAttachment",
    "ContactAttachment",
    "UnsupportedAttachment",
    "MediaDescriptor",
    "ThumbnailDescriptor",
    "LocationAttachment",
    "PostAttachment",
    "SharedAttachment",
    "ReelAttachment",
    "ProfileAttachment",
    "ProductAttachment",
    "ExternalAttachment",
    "Post",
    "Author",
    "GroupInfo",
    "Media",
    "Image",
    "Dimension",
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
    # Timestamps
    "ReadReceipt",
    "DeliveryReceipt",
    "MarkFolderSeen",
    "MarkRead",
    "MarkUnread",
    # Messages
    "Message",
    "MessageType",
    "Mention",
    "Mentions",
    "QuotedMessage",
    "E2EEMetadata",
    "MessageRemove",
    "MessageReaction",
    "MessageUnsend",
    "EditEvent",
    "UndecryptableEvent",
    "ChatState",
    "Reaction",
    "TextSize",
    "TypingState",
    "UndecryptableReason",
    "E2EESignalType",
    "MessageProvenance",
    # Outbound E2EE actions
    "MessageAction",
    "ReactionAction",
    "EditAction",
    "RevokeAction",
    "AnyAction",
    # Message Data
    "MessageData",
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
    # Event
    "EventType",
    "EventDispatcher",
    "EventCallback",
    # Errors
    "FBChatError",
    "MessageNotSentError",
    "MessageDeliveryUnknownError",
    # Message Response
    "MessageSearchStatus",
    "MessageSearchResult",
    # Thread state read from Lightspeed
    "PinnedMessage",
    "ThreadSettings",
    "ThreadState",
]


# The E2EE session pulls in the SQLite key store (aiosqlite) and the whole
# e2ee stack.  Export it lazily so `import fbchat_muqit` stays light.
_E2EE_EXPORTS = {
    "E2EEAlreadyRunningError",
    "E2EEError",
    "E2EERegistrationError",
    "E2EESession",
    "E2EESessionConfig",
}


def __getattr__(name):
    if name in _E2EE_EXPORTS:
        from .e2ee import session as _session

        return getattr(_session, name)
    if name == "PinnedMessage":
        from .dgw.lightspeed import PinnedMessage

        return PinnedMessage
    if name == "ThreadSettings":
        from .models.thread_settings import ThreadSettings

        return ThreadSettings
    if name == "ThreadState":
        from .dgw.lightspeed import ThreadState

        return ThreadState
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
