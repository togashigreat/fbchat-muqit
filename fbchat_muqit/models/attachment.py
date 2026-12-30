from __future__ import annotations

from enum import Enum
from typing import List, Optional, Union

from msgspec import Struct, field

from .deltas.custom_type import PostId, Value
from .media import MediaDescriptor, ThumbnailDescriptor


class AttachmentType(str, Enum):
    IMAGE = "MessageImage"
    VIDEO = "MessageVideo"
    AUDIO = "MessageAudio"
    GIF = "MessageAnimatedImage"
    STICKER = "Sticker"
    FILE = "MessageFile"
    LOCATION = "MessageLocation"
    SHARE = "ExtensibleMessageAttachment"
    FACEBOOKPOST = "Story"
    EXTERNALURL = "ExternalUrl"
    FACEBOOKPROFILE = "User"
    FACEBOOKSTORY = "source:fb_story"
    FACEBOOKREEL = "Video"
    FACEBOOKPRODUCT = "CommerceProductItemShare"
    FACEBOOKGAME = "MessengerBusinessMessage"
    MessengerCommunityInviteLink = "XFBMessengerCommunityInviteLink"
    CONTACT = "Contact"
    CONTACT_SHARE = "ContactShare"
    LOCATION_SHARE = "LocationShare"
    UNSUPPORTED = "Unsupported"


class Dimension(Struct, eq=True, frozen=True):
    """Width and height of an image or video."""

    width: int = field(name="x", default=0)
    """Width of the image."""
    height: int = field(name="y", default=0)
    """Height of the image."""


class Image(Struct, eq=True, frozen=True):
    """An image URL with optional dimensions."""

    url: str = field(name="uri", default="")
    """URL of the image."""
    height: int = 0
    """Height of the image."""
    width: int = 0
    """Width of the image."""


class Media(Struct, eq=True, frozen=True):
    """Preview and playback metadata for remote Messenger media."""

    preview: Optional[Image] = field(name="image", default=None)
    """Thumbnail's information."""
    id: str = ""
    """The id of the picture/video."""
    is_playable: bool = False
    """True if it is a video otherwise False."""
    playable_url: Optional[str] = None
    """The URL to play the video."""
    playable_duration: int = 0
    """Duration in milliseconds, or 0 when unknown."""
    type: Optional[str] = field(name="__typename", default=None)
    """Can be an Image/Video/Audio."""


class Author(Struct, eq=True, frozen=True, tag="User", tag_field="__typename"):
    """Profile details of the author of a shared attachment."""

    id: str = ""
    """The Facebook uid of the Post Author (user, page)."""
    name: str = ""
    """Name of the author."""
    picture: Optional[Image] = field(name="profile_picture", default=None)
    """Profile picture information of the `Author`."""
    url: str = field(name="url", default="")
    """The `Author`'s profile URL."""
    cover_photo: dict = {}
    """The Author's profile cover photo, when provided."""


class GroupInfo(Struct, frozen=True, eq=True):
    """Minimum group information."""

    name: str = ""
    """Group name."""
    url: str = ""
    """Group's URL."""


class Post(Struct, eq=True, frozen=True, tag="Story", tag_field="__typename"):
    """Shared Facebook Post's information."""

    author: List[Author] = field(name="actors", default_factory=list)
    """The `Author` of the post."""
    feedback_id: PostId = field(name="feedback", default_factory=PostId)
    """Encoded post id used for reacting, sharing, commenting etc."""
    post_id: str = ""
    """Facebook post id of the `Post`."""
    creation_time: int = 0
    """The time the post was published."""
    description: Optional[Value] = None
    """Description of the post."""
    title: Optional[Value] = None
    """Title of the post."""
    group: Optional[GroupInfo] = field(name="to", default=None)
    """If it is a Group post, some info may be included."""


class ImageAttachment(Struct, eq=True, frozen=True, tag="MessageImage", tag_field="__typename"):
    """Image attachment, remote or end-to-end encrypted.

    Ordinary images carry remote preview URLs; encrypted images carry a
    :class:`MediaDescriptor` in :attr:`media` and decrypt only through
    ``client.messenger.download_media(message)``.  An encrypted descriptor is never
    presented as a directly viewable URL.
    """

    id: str = field(name="legacy_attachment_id", default="")
    """The legacy attachment id."""
    filename: str = ""
    """The filename of the image, when known."""
    preview: Optional[Image] = None
    """The preview of the image."""
    large_preview: Optional[Image] = None
    """The desktop preview of the image."""
    thumbnail: Optional[Image] = None
    """The thumbnail image."""
    original_dimensions: Optional[Dimension] = None
    """Width and height of the image."""
    original_extension: str = ""
    """Extension such as jpg or png."""
    render_as_sticker: bool = False
    """Whether sent as a sticker."""
    media: Optional[MediaDescriptor] = None
    """Encrypted media descriptor (E2EE only)."""
    encrypted_thumbnail: Optional[ThumbnailDescriptor] = None
    """Encrypted thumbnail descriptor (E2EE only)."""
    hd_type: Optional[str] = None
    """Image HD hint, when the sender set one."""
    type: AttachmentType = AttachmentType.IMAGE
    """Type of the attachment."""

    @property
    def width(self) -> int:
        return self.original_dimensions.width if self.original_dimensions else 0

    @property
    def height(self) -> int:
        return self.original_dimensions.height if self.original_dimensions else 0


class VideoAttachment(Struct, eq=True, frozen=True, tag="MessageVideo", tag_field="__typename"):
    """Video attachment, remote or end-to-end encrypted."""

    id: str = field(name="legacy_attachment_id", default="")
    """The id of the video."""
    filename: str = ""
    """Filename of the video."""
    playable_url: str = ""
    """URL for playing or downloading the video."""
    preview: Optional[Image] = field(name="chat_image", default=None)
    """Preview image of the video."""
    large_preview: Optional[Image] = field(name="large_image", default=None)
    """Desktop preview image of the video."""
    playable_duration: int = field(name="playable_duration_in_ms", default=0)
    """Duration in milliseconds."""
    original_dimensions: Optional[Dimension] = None
    """Height and width of the video."""
    media: Optional[MediaDescriptor] = None
    """Encrypted media descriptor (E2EE only)."""
    encrypted_thumbnail: Optional[ThumbnailDescriptor] = None
    """Encrypted thumbnail descriptor (E2EE only)."""
    gif_playback: bool = False
    """True for a GIF played on loop (E2EE video branch)."""
    is_hd: bool = False
    """True when the sender marked the video as HD."""
    gif_attribution: Optional[str] = None
    """Provider attribution for a GIF, when set."""
    accessibility_label: Optional[str] = None
    """Alt text attached to the media, when present."""
    type: AttachmentType = AttachmentType.VIDEO
    """Type of the attachment."""

    @property
    def width(self) -> int:
        return self.original_dimensions.width if self.original_dimensions else 0

    @property
    def height(self) -> int:
        return self.original_dimensions.height if self.original_dimensions else 0

    @property
    def seconds(self) -> int:
        return self.playable_duration // 1000


class GifAttachment(Struct, eq=True, frozen=True, tag="MessageAnimatedImage", tag_field="__typename"):
    """Animated image attachment, remote or end-to-end encrypted."""

    id: str = field(name="legacy_attachment_id", default="")
    """GIF id of the attachment."""
    filename: str = ""
    """Filename of the GIF."""
    animated_image: Optional[Image] = None
    """The GIF information including its URL."""
    preview_image: Optional[Image] = None
    """Preview of the GIF."""
    original_dimensions: Optional[Dimension] = None
    """Dimensions of the GIF."""
    media: Optional[MediaDescriptor] = None
    """Encrypted media descriptor (E2EE only)."""
    encrypted_thumbnail: Optional[ThumbnailDescriptor] = None
    """Encrypted thumbnail descriptor (E2EE only)."""
    seconds: int = 0
    """Duration in whole seconds, when known."""
    gif_attribution: Optional[str] = None
    """Provider attribution for the GIF, when set."""
    accessibility_label: Optional[str] = None
    """Alt text attached to the media, when present."""
    is_hd: bool = False
    """True when the sender marked the GIF as HD."""
    type: AttachmentType = AttachmentType.GIF
    """Type of the attachment."""

    @property
    def width(self) -> int:
        return self.original_dimensions.width if self.original_dimensions else 0

    @property
    def height(self) -> int:
        return self.original_dimensions.height if self.original_dimensions else 0


class StickerAttachment(Struct, eq=True, frozen=True, tag="Sticker", tag_field="__typename"):
    """Sticker attachment, remote or end-to-end encrypted."""

    id: str = ""
    """The id of the sticker."""
    url: str = ""
    """The URL of the sticker."""
    pack: Value = field(default_factory=Value)
    """The pack id of the sticker, when part of a pack."""
    label: str = ""
    """The label/words used for this sticker."""
    frame_count: int = 0
    """Frame count if animated."""
    frame_rate: int = 0
    """Frame rate if animated."""
    frames_per_row: int = 0
    """Animated sticker frames per row."""
    frames_per_column: int = 0
    """Animated sticker frames per column."""
    width: int = 0
    """Width of the sticker."""
    height: int = 0
    """Height of the sticker."""
    sprite_image: Optional[Image] = None
    """Sprite sheet of the sticker."""
    sprite_image_2x: Optional[Image] = None
    """Desktop sprite sheet of the sticker."""
    padded_sprite_image_2x: Optional[Image] = None
    """Padded sprite sheet."""
    media: Optional[MediaDescriptor] = None
    """Encrypted media descriptor (E2EE only)."""
    encrypted_thumbnail: Optional[ThumbnailDescriptor] = None
    """Encrypted thumbnail descriptor (E2EE only)."""
    animated: bool = False
    """True when the sender marked the sticker animated."""
    accessibility_label: Optional[str] = None
    """Alt text the sender attached."""
    mustache_text: Optional[str] = None
    """Text overlaid on the sticker, when present."""
    is_third_party: Optional[bool] = None
    """Whether the sticker came from a third-party pack."""
    receiver_fetch_id: Optional[str] = None
    """Opaque server-side receiver-fetch id for a sticker referenced without a blob."""
    mimetype: Optional[str] = None
    """MIME type declared by the sticker transport, when present."""
    type: AttachmentType = AttachmentType.STICKER
    """Type of the attachment."""


class AudioAttachment(Struct, eq=True, frozen=True, tag="MessageAudio", tag_field="__typename"):
    """Audio or voice-note attachment."""

    filename: str = ""
    """Filename of the audio."""
    playable_url: str = ""
    """Playable URL of the audio."""
    playable_duration: int = field(name="playable_duration_in_ms", default=0)
    """Duration in milliseconds."""
    is_voicemail: bool = False
    """Whether it is a voicemail."""
    id: str = ""
    """Attachment id."""
    media: Optional[MediaDescriptor] = None
    """Encrypted media descriptor (E2EE only)."""
    mimetype: Optional[str] = None
    """MIME type, when known."""
    ptt: bool = False
    """True for an encrypted voice note (push-to-talk)."""
    waveform: Optional[bytes] = None
    """Opaque waveform samples for a voice note."""
    type: AttachmentType = AttachmentType.AUDIO
    """Type of the attachment."""

    @property
    def seconds(self) -> int:
        return self.playable_duration // 1000


class FileAttachment(Struct, eq=True, frozen=True, tag="MessageFile", tag_field="__typename"):
    """General file attachment, remote or end-to-end encrypted."""

    download_url: Optional[str] = field(name="url", default=None)
    """The URL of the file, when downloadable remotely."""
    mimetype: Optional[str] = None
    """Type of the file such as pdf or txt."""
    is_malicious: Optional[bool] = None
    """Whether the file is flagged as malicious."""
    id: str = ""
    """Attachment id."""
    filename: str = ""
    """Filename of the file, when known."""
    media: Optional[MediaDescriptor] = None
    """Encrypted media descriptor (E2EE only)."""
    page_count: Optional[int] = None
    """Page count for documents that have one."""
    file_length: Optional[int] = None
    """Plaintext file length in bytes, when known."""
    type: AttachmentType = AttachmentType.FILE
    """Type of the attachment."""

    @property
    def file_name(self) -> str:
        return self.filename


class LocationAttachment(Struct, eq=True, frozen=True, tag="MessageLocation", tag_field="__typename"):
    """Location attachment with coordinates."""

    id: str = ""
    """Id of the attachment."""
    url: str = ""
    """Location's URL."""
    media: Optional[Media] = None
    """The preview of the location attachment."""
    address: Optional[str] = None
    """Address of the location."""
    latitude: Optional[float] = None
    """Latitude of the location."""
    longitude: Optional[float] = None
    """Longitude of the location."""
    is_live: bool = False
    """True if the location is live."""
    name: Optional[str] = None
    """Place name, when included."""
    type: AttachmentType = AttachmentType.LOCATION
    """Type of the attachment."""


class PostAttachment(Struct, eq=True, frozen=False, tag="Story", tag_field="__typename"):
    """Represents a Facebook Post attachment shared to Messenger."""

    id: str = ""
    title: str = ""
    description: str = ""
    post_preview: Optional[Media] = None
    post_url: str = ""
    post: Optional[Post] = None
    source: Optional[str] = None
    type: AttachmentType = AttachmentType.FACEBOOKPOST


class SharedAttachment(Struct, eq=True, frozen=True, tag="ExtensibleMessageAttachment", tag_field="__typename"):
    """Represents an unknown attachment shared to Messenger."""

    id: str = ""
    title: Optional[str] = None
    description: Optional[str] = None
    media: Optional[Media] = None
    type: AttachmentType = AttachmentType.FACEBOOKSTORY


class ReelAttachment(Struct, eq=True, frozen=False, tag="Reel", tag_field="__typename"):
    """Represents a Facebook Reel shared to Messenger."""

    id: str = ""
    url: str = ""
    media: Optional[Media] = None
    source: str = ""
    video_id: str = ""
    title: str = ""
    description: Optional[str] = None
    type: AttachmentType = AttachmentType.FACEBOOKREEL


class ProfileAttachment(Struct, eq=True, frozen=True, tag="User", tag_field="__typename"):
    """Facebook profile share attachment."""

    id: str = ""
    profile_id: str = ""
    profile_name: str = ""
    profile_url: str = ""
    profile_picture: Optional[Image] = None
    cover_photo: Optional[Image] = None
    type: AttachmentType = AttachmentType.FACEBOOKPROFILE


class ExternalAttachment(Struct, eq=True, frozen=True, tag="ExternalUrl", tag_field="__typename"):
    """Any external link attachment (YouTube, website, etc.)."""

    id: str = ""
    url: str = ""
    media: Optional[Media] = None
    title: Optional[str] = None
    description: Optional[str] = None
    type: AttachmentType = AttachmentType.EXTERNALURL


class ProductAttachment(Struct, frozen=True, eq=True, tag="CommerceProductItemShare", tag_field="__typename"):
    """Shared Facebook product attachment."""

    id: str = ""
    product_name: str = ""
    product_price: str = ""
    url: str = ""
    type: AttachmentType = AttachmentType.FACEBOOKPRODUCT


class ContactAttachment(Struct, eq=True, frozen=True, tag="Contact", tag_field="__typename"):
    """A shared contact card, inline or encrypted."""

    display_name: Optional[str] = None
    """The contact's display name, when included."""
    vcard: Optional[str] = None
    """An inline vCard string."""
    media: Optional[MediaDescriptor] = None
    """A downloadable encrypted vCard blob."""
    type: AttachmentType = AttachmentType.CONTACT
    """Type of the attachment."""

    def __post_init__(self) -> None:
        for name in ("display_name", "vcard"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be a str or None")
        if self.media is not None and not isinstance(self.media, MediaDescriptor):
            raise TypeError("media must be a MediaDescriptor or None")


class UnsupportedAttachment(Struct, eq=True, frozen=True, tag="Unsupported", tag_field="__typename"):
    """A recognised encrypted content branch the library does not interpret yet.

    The opaque payload is retained so nothing is silently dropped, but is
    omitted from ``repr()`` because it may contain user content.
    """

    raw_content_type: str
    """The protobuf branch name, or a diagnostic path when unusable."""
    application_payload: bytes = b""
    """The serialized ``ConsumerApplication``, retained for later interpretation."""
    type: AttachmentType = AttachmentType.UNSUPPORTED
    """Type of the attachment."""

    def __post_init__(self) -> None:
        if not isinstance(self.raw_content_type, str) or not self.raw_content_type:
            raise TypeError("raw_content_type must be a non-empty str")
        if not isinstance(self.application_payload, bytes):
            raise TypeError("application_payload must be bytes")

    def __repr__(self) -> str:
        return (
            "UnsupportedAttachment("
            f"raw_content_type={self.raw_content_type!r}, "
            f"application_payload=<{len(self.application_payload)} bytes>)"
        )


class ExtUrl(Struct, eq=False, frozen=True, tag="ExternalUrl", tag_field="__typename"):
    id: str = ""


class MsgLoc(Struct, eq=False, frozen=True, tag="MessageLocation", tag_field="__typename"):
    id: str = ""


class VideoTarget(Struct, eq=False, frozen=True, tag="Video", tag_field="__typename"):
    id: str = ""
    video_id: str = ""


class MediaContainer(Struct, eq=False, frozen=True, tag="MediaContainerMediaSet", tag_field="__typename"):
    id: str = ""


class FBProduct(Struct, eq=False, frozen=True, tag="CommerceProductItemShare", tag_field="__typename"):
    id: str = ""


class FBGame(Struct, eq=False, frozen=True, tag="MessengerBusinessMessage", tag_field="__typename"):
    id: str = ""
    message: str = ""


TargetType = Union[Post, Author, ExtUrl, MsgLoc, VideoTarget, MediaContainer, FBProduct, FBGame, None]

BlobAttachment = Union[ImageAttachment, VideoAttachment, GifAttachment, FileAttachment, AudioAttachment]

Attachment = Union[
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
]
