"""Builders and parsers for non-blob media branches.

Each milestone adds the branches it implements here, next to the model it feeds,
so Layer B stays one file of *dispatch* and the per-type detail lives with the
type.  Nothing here performs I/O.
"""
from __future__ import annotations

from typing import Optional

from ...models.attachment import (
    AudioAttachment,
    ContactAttachment,
    Dimension,
    FileAttachment,
    GifAttachment,
    ImageAttachment,
    LocationAttachment,
    StickerAttachment,
    VideoAttachment,
)
from ...models.media import MediaDescriptor, ThumbnailDescriptor
from ...models.message import Message, MessageType
from ..armadillo.proto.media_transport import (
    AudioTransportVersion,
    ContactTransportVersion,
    DocumentTransportVersion,
    ImageTransportVersion,
    StickerTransportVersion,
    VideoTransportVersion,
    wrap,
    unwrap,
)
from ..armadillo.proto.waConsumerApplication import WAConsumerApplication_pb2 as consumer_pb
from ..armadillo.proto.waMediaTransport import WAMediaTransport_pb2 as media_pb
from ..media.container import build_media_transport, parse_media_transport
from ..media.errors import MediaContainerError, MediaError

__all__ = [
    "build_location_message",
    "decode_location_message",
    "build_image_message",
    "decode_image_message",
    "build_sticker_message",
    "decode_sticker_message",
    "build_video_message",
    "decode_video_message",
    "build_audio_message",
    "decode_audio_message",
    "build_document_message",
    "decode_document_message",
    "build_contact_message",
    "decode_contact_message",
    "build_contacts_array_message",
    "decode_contacts_array_message",
]


def _coordinate(value: object, name: str, limit: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    number = float(value)
    if not -limit <= number <= limit:
        raise ValueError(f"{name} must be between -{limit} and {limit}")
    return number


def build_location_message(
    latitude: float,
    longitude: float,
    *,
    name: Optional[str] = None,
    address: Optional[str] = None,
) -> consumer_pb.ConsumerApplication:
    """Build a ``locationMessage`` consumer application.

    Coordinates are range-checked here, on the outbound side only: we never send
    a location we know is invalid, while a received one is still delivered as
    the sender encoded it.
    """
    lat = _coordinate(latitude, "latitude", 90.0)
    lon = _coordinate(longitude, "longitude", 180.0)
    for value, field_name in ((name, "name"), (address, "address")):
        if value is not None and not isinstance(value, str):
            raise TypeError(f"{field_name} must be a str or None")
    value = consumer_pb.ConsumerApplication()
    location = value.payload.content.locationMessage
    location.location.degreesLatitude = lat
    location.location.degreesLongitude = lon
    if name is not None:
        location.location.name = name
    if address is not None:
        location.address = address
    return value


def decode_location_message(location_message, common: dict) -> Message:
    """Turn a ``LocationMessage`` protobuf into a canonical message."""
    location = location_message.location
    attachment = LocationAttachment(
        latitude=location.degreesLatitude if location.HasField("degreesLatitude") else 0.0,
        longitude=location.degreesLongitude if location.HasField("degreesLongitude") else 0.0,
        name=location.name if location.HasField("name") else None,
        address=location_message.address if location_message.HasField("address") else None,
    )
    return Message(
        **common,
        message_type=MessageType.LOCATION,
        attachments=(attachment,),
    )


def build_image_message(
    descriptor: MediaDescriptor,
    *,
    width: int,
    height: int,
    caption: Optional[str] = None,
    thumbnail: Optional[ThumbnailDescriptor] = None,
) -> consumer_pb.ConsumerApplication:
    """Build an ``imageMessage`` consumer application.

    Shape (verified against ``waMediaTransport.proto``)::

        Content.imageMessage.image = SubProtocol {
            payload = ImageTransport {
                integral  { transport = WAMediaTransport{integral, ancillary} }
                ancillary { height, width }
            }
            version = 1
        }

    ``width``/``height`` are required because Messenger refuses to render an
    image without non-empty dimensions, and iOS additionally requires the
    thumbnail to carry them.
    """
    if not isinstance(descriptor, MediaDescriptor):
        raise TypeError("descriptor must be a MediaDescriptor")
    for value, name in ((width, "width"), (height, "height")):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be an int")
        if value <= 0:
            raise ValueError(f"{name} must be positive")
    if caption is not None and not isinstance(caption, str):
        raise TypeError("caption must be a str or None")

    # Messenger Lite requires a usable thumbnail source to render an image
    # bubble.  Without a JPEG codec we cannot synthesize inline JPEG bytes, so
    # describe the already-uploaded image as the downloadable thumbnail, which
    # is exactly what Lite's own sender does (its thumbnail descriptor
    # duplicates the full-size media descriptor).  The full dimensions match
    # that wire shape too.
    if thumbnail is None:
        thumbnail = ThumbnailDescriptor(
            width=width,
            height=height,
            downloadable=descriptor,
        )
    transport = media_pb.ImageTransport()
    transport.integral.transport.CopyFrom(
        build_media_transport(descriptor, thumbnail=thumbnail)
    )
    transport.ancillary.height = height
    transport.ancillary.width = width
    transport.ancillary.hdType = media_pb.ImageTransport.Ancillary.NONE

    value = consumer_pb.ConsumerApplication()
    image = value.payload.content.imageMessage
    image.image.CopyFrom(wrap(transport, ImageTransportVersion))
    # The reference always writes the caption submessage (empty when there is
    # no caption).  Its presence is part of the image message shape some
    # clients expect; only a non-empty text is meaningful.
    image.caption.SetInParent()
    if caption is not None:
        image.caption.text = caption
    return value


def decode_image_message(image_message, common: dict) -> Optional[Message]:
    """Decode an ``ImageMessage`` protobuf into a canonical message.

    ``None`` means "recognised branch, unusable payload" — the caller surfaces
    it as an unsupported attachment rather than failing the stanza.
    """
    if not image_message.HasField("image"):
        return None
    try:
        transport = unwrap(
            image_message.image, media_pb.ImageTransport, ImageTransportVersion
        )
    except MediaError as exc:  # pragma: no cover - MediaError is not raised here
        return None
    except ValueError:
        return None
    if not transport.HasField("integral") or not transport.integral.HasField("transport"):
        return None
    try:
        descriptor, thumbnail = parse_media_transport(transport.integral.transport)
    except (MediaContainerError, MediaError):
        return None
    ancillary = transport.ancillary if transport.HasField("ancillary") else None
    caption = None
    if image_message.HasField("caption") and image_message.caption.text:
        caption = image_message.caption.text
    hd_type = None
    if (
        ancillary is not None
        and ancillary.HasField("hdType")
        and ancillary.hdType != media_pb.ImageTransport.Ancillary.NONE
    ):
        hd_type = media_pb.ImageTransport.Ancillary.HdType.Name(ancillary.hdType)
    width = ancillary.width if ancillary is not None and ancillary.HasField("width") else 0
    height = ancillary.height if ancillary is not None and ancillary.HasField("height") else 0
    attachment = ImageAttachment(
        original_dimensions=Dimension(height=height, width=width),
        media=descriptor,
        encrypted_thumbnail=thumbnail,
        hd_type=hd_type,
    )
    return Message(
        **common,
        text=caption,
        message_type=MessageType.IMAGE,
        attachments=(attachment,),
    )


# -- shared per-type transport plumbing ---------------------------------------

def _wrap_typed(
    descriptor: MediaDescriptor,
    transport_type,
    version: int,
    *,
    ancillary: dict,
    thumbnail: Optional[ThumbnailDescriptor] = None,
    integral: Optional[dict] = None,
    thumbnail_size: Optional[tuple[int, int]] = None,
):
    """Build ``{Integral{transport}, Ancillary{…}}`` and wrap it in a SubProtocol.

    Every one of the six media transports has the same inner shape and differs
    only in its ancillary fields, so the shared part lives here and each builder
    passes just its own fields.
    """
    transport = transport_type()
    transport.integral.transport.CopyFrom(
        build_media_transport(
            descriptor, thumbnail=thumbnail, thumbnail_size=thumbnail_size
        )
    )
    for name, value in (integral or {}).items():
        if value is not None:
            setattr(transport.integral, name, value)
    for name, value in ancillary.items():
        if value is not None:
            setattr(transport.ancillary, name, value)
    return wrap(transport, version)


def _unwrap_typed(sub_protocol, transport_type, version: int):
    """Unwrap a typed transport, or ``None`` when it is unusable.

    ``None`` is the "recognised branch, unusable payload" outcome: the caller
    surfaces it as an ``UnsupportedAttachment`` rather than failing the stanza.
    """
    try:
        return unwrap(sub_protocol, transport_type, version)
    except ValueError:
        # MediaTransportCodecError subclasses ValueError: absent/unsupported
        # version, absent payload, or malformed protobuf.
        return None


def _transport_descriptor(transport):
    """Read the shared descriptor out of a typed transport, or ``None``."""
    if not transport.HasField("integral") or not transport.integral.HasField("transport"):
        return None
    try:
        return parse_media_transport(transport.integral.transport)
    except (MediaContainerError, MediaError):
        return None


def _optional_uint(container, name: str) -> int:
    return getattr(container, name) if container is not None and container.HasField(name) else 0


def _optional_str(container, name: str) -> Optional[str]:
    """A string ancillary field, or ``None`` when it is absent.

    Absent stays ``None`` rather than becoming ``""`` so "the sender sent no
    label" is distinguishable from "the label is empty".
    """
    return (
        getattr(container, name)
        if container is not None and container.HasField(name)
        else None
    )


def _optional_bytes(container, name: str) -> Optional[bytes]:
    return (
        getattr(container, name)
        if container is not None and container.HasField(name)
        else None
    )


# -- stickers ------------------------------------------------------------------


def build_sticker_message(
    descriptor: MediaDescriptor,
    *,
    width: int,
    height: int,
    animated: bool = False,
    thumbnail: Optional[ThumbnailDescriptor] = None,
) -> consumer_pb.ConsumerApplication:
    """Build a ``stickerMessage`` consumer application.

    The descriptor must have been uploaded with ``MediaType.IMAGE``: the
    reference maps message stickers to ``MediaImage`` keys.
    """
    if not isinstance(descriptor, MediaDescriptor):
        raise TypeError("descriptor must be a MediaDescriptor")
    for value, name in ((width, "width"), (height, "height")):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be an int")
        if value <= 0:
            raise ValueError(f"{name} must be positive")
    if not isinstance(animated, bool):
        raise TypeError("animated must be a bool")
    value = consumer_pb.ConsumerApplication()
    value.payload.content.stickerMessage.sticker.CopyFrom(
        _wrap_typed(
            descriptor,
            media_pb.StickerTransport,
            StickerTransportVersion,
            ancillary={"width": width, "height": height},
            thumbnail=thumbnail,
            # The reference sets no `isAnimated` field for a static sticker.
            # Writing `false` explicitly is a
            # different wire value from omitting it, and the image milestone
            # showed that "accepted but different from the reference" is how
            # a message renders blank.  Only set it when true.
            integral={"isAnimated": True} if animated else None,
            thumbnail_size=(width, height),
        )
    )
    return value


def decode_sticker_message(sticker_message, common: dict) -> Optional[Message]:
    """Decode a ``StickerMessage`` protobuf into a canonical message.

    Two shapes are valid on the wire:

    * a full ``StickerTransport`` with an uploaded encrypted media descriptor;
    * a server-side receiver-fetch sticker carrying ``receiverFetchID`` plus
      preview dimensions and MIME type instead of a downloadable blob.

    ``None`` means the branch is present but carries neither shape.
    """
    if not sticker_message.HasField("sticker"):
        return None
    transport = _unwrap_typed(
        sticker_message.sticker, media_pb.StickerTransport, StickerTransportVersion
    )
    if transport is None:
        return None
    integral = transport.integral if transport.HasField("integral") else None
    ancillary = transport.ancillary if transport.HasField("ancillary") else None
    receiver_fetch_id = None
    if integral is not None and integral.HasField("receiverFetchID"):
        receiver_fetch_id = integral.receiverFetchID
    if (
        receiver_fetch_id is None
        and ancillary is not None
        and ancillary.HasField("receiverFetchID")
    ):
        receiver_fetch_id = ancillary.receiverFetchID
    mimetype = None
    if (
        integral is not None
        and integral.HasField("transport")
        and integral.transport.HasField("ancillary")
        and integral.transport.ancillary.HasField("mimetype")
    ):
        mimetype = integral.transport.ancillary.mimetype

    parsed = _transport_descriptor(transport)
    if parsed is None and receiver_fetch_id is None:
        return None
    if parsed is not None:
        descriptor, thumbnail = parsed
    else:
        descriptor = thumbnail = None
    attachment = StickerAttachment(
        width=_optional_uint(ancillary, "width"),
        height=_optional_uint(ancillary, "height"),
        animated=(
            integral.isAnimated
            if integral is not None and integral.HasField("isAnimated")
            else False
        ),
        media=descriptor,
        encrypted_thumbnail=thumbnail,
        accessibility_label=_optional_str(ancillary, "accessibilityLabel"),
        mustache_text=_optional_str(ancillary, "mustacheText"),
        is_third_party=(
            ancillary.isThirdParty
            if ancillary is not None and ancillary.HasField("isThirdParty")
            else None
        ),
        receiver_fetch_id=receiver_fetch_id,
        mimetype=mimetype,
    )
    return Message(
        **common,
        message_type=MessageType.STICKER,
        attachments=(attachment,),
    )


# -- video and GIF -------------------------------------------------------------


def build_video_message(
    descriptor: MediaDescriptor,
    *,
    width: int,
    height: int,
    seconds: int = 0,
    gif_playback: bool = False,
    caption: Optional[str] = None,
    thumbnail: Optional[ThumbnailDescriptor] = None,
) -> consumer_pb.ConsumerApplication:
    """Build a ``videoMessage`` consumer application.

    A GIF is the same message with ``gif_playback=True``; its media type stays
    ``MediaVideo``.  ``seconds`` is whole seconds.
    """
    if not isinstance(descriptor, MediaDescriptor):
        raise TypeError("descriptor must be a MediaDescriptor")
    for value, name in ((width, "width"), (height, "height")):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be an int")
        if value <= 0:
            raise ValueError(f"{name} must be positive")
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        raise ValueError("seconds must be a non-negative int")
    if not isinstance(gif_playback, bool):
        raise TypeError("gif_playback must be a bool")
    if caption is not None and not isinstance(caption, str):
        raise TypeError("caption must be a str or None")
    value = consumer_pb.ConsumerApplication()
    message = value.payload.content.videoMessage
    message.video.CopyFrom(
        _wrap_typed(
            descriptor,
            media_pb.VideoTransport,
            VideoTransportVersion,
            ancillary={
                "seconds": seconds,
                "gifPlayback": gif_playback,
                "height": height,
                "width": width,
            },
            thumbnail=thumbnail,
            thumbnail_size=(width, height),
        )
    )
    # Match the reference's always-present caption submessage and treat an
    # empty caption as absent when decoding.
    message.caption.SetInParent()
    if caption is not None:
        message.caption.text = caption
    return value


def decode_video_message(video_message, common: dict) -> Optional[Message]:
    if not video_message.HasField("video"):
        return None
    transport = _unwrap_typed(
        video_message.video, media_pb.VideoTransport, VideoTransportVersion
    )
    if transport is None:
        return None
    parsed = _transport_descriptor(transport)
    if parsed is None:
        return None
    descriptor, thumbnail = parsed
    ancillary = transport.ancillary if transport.HasField("ancillary") else None
    caption = (
        video_message.caption.text
        if video_message.HasField("caption") and video_message.caption.text
        else None
    )
    gif_attribution = None
    if ancillary is not None and ancillary.HasField("gifAttribution"):
        gif_attribution = media_pb.VideoTransport.Ancillary.Attribution.Name(
            ancillary.gifAttribution
        )
    width = _optional_uint(ancillary, "width")
    height = _optional_uint(ancillary, "height")
    seconds = _optional_uint(ancillary, "seconds")
    gif_playback = (
        ancillary.gifPlayback
        if ancillary is not None and ancillary.HasField("gifPlayback")
        else False
    )
    dimensions = Dimension(height=height, width=width)
    if gif_playback:
        attachment = GifAttachment(
            original_dimensions=dimensions,
            media=descriptor,
            encrypted_thumbnail=thumbnail,
            seconds=seconds,
            gif_attribution=gif_attribution,
            accessibility_label=_optional_str(ancillary, "accessibilityLabel"),
            is_hd=(
                bool(ancillary.isHd)
                if ancillary is not None and ancillary.HasField("isHd")
                else False
            ),
        )
        message_type = MessageType.GIF
    else:
        attachment = VideoAttachment(
            original_dimensions=dimensions,
            playable_duration=seconds * 1000,
            media=descriptor,
            encrypted_thumbnail=thumbnail,
            gif_playback=False,
            is_hd=(
                bool(ancillary.isHd)
                if ancillary is not None and ancillary.HasField("isHd")
                else False
            ),
            gif_attribution=gif_attribution,
            accessibility_label=_optional_str(ancillary, "accessibilityLabel"),
        )
        message_type = MessageType.VIDEO
    return Message(
        **common,
        text=caption,
        message_type=message_type,
        attachments=(attachment,),
    )


# -- audio and voice notes -----------------------------------------------------


def build_audio_message(
    descriptor: MediaDescriptor,
    *,
    seconds: int = 0,
    ptt: bool = False,
) -> consumer_pb.ConsumerApplication:
    """Build an ``audioMessage`` consumer application.

    ``ptt=True`` marks a voice note.  The *upload* for either form must use
    ``MediaType.AUDIO``; the media layer rewrites that to ``ptt`` on the wire for
    Messenger.
    """
    if not isinstance(descriptor, MediaDescriptor):
        raise TypeError("descriptor must be a MediaDescriptor")
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        raise ValueError("seconds must be a non-negative int")
    if not isinstance(ptt, bool):
        raise TypeError("ptt must be a bool")
    value = consumer_pb.ConsumerApplication()
    message = value.payload.content.audioMessage
    message.audio.CopyFrom(
        _wrap_typed(
            descriptor,
            media_pb.AudioTransport,
            AudioTransportVersion,
            ancillary={"seconds": seconds},
        )
    )
    if ptt:
        message.PTT = True
    return value


def decode_audio_message(audio_message, common: dict) -> Optional[Message]:
    if not audio_message.HasField("audio"):
        return None
    transport = _unwrap_typed(
        audio_message.audio, media_pb.AudioTransport, AudioTransportVersion
    )
    if transport is None:
        return None
    parsed = _transport_descriptor(transport)
    if parsed is None:
        return None
    descriptor, _thumbnail = parsed
    ancillary = transport.ancillary if transport.HasField("ancillary") else None
    attachment = AudioAttachment(
        playable_duration=_optional_uint(ancillary, "seconds") * 1000,
        media=descriptor,
        mimetype=descriptor.mimetype,
        ptt=bool(audio_message.PTT) if audio_message.HasField("PTT") else False,
        waveform=_optional_bytes(ancillary, "waveform"),
    )
    return Message(
        **common,
        message_type=MessageType.AUDIO,
        attachments=(attachment,),
    )


# -- documents -----------------------------------------------------------------


def build_document_message(
    descriptor: MediaDescriptor,
    *,
    file_name: Optional[str] = None,
    page_count: Optional[int] = None,
) -> consumer_pb.ConsumerApplication:
    """Build a ``documentMessage`` consumer application.

    ``fileName`` lives on the message, not in the transport.
    """
    if not isinstance(descriptor, MediaDescriptor):
        raise TypeError("descriptor must be a MediaDescriptor")
    if file_name is not None and not isinstance(file_name, str):
        raise TypeError("file_name must be a str or None")
    if page_count is not None:
        if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 0:
            raise ValueError("page_count must be a non-negative int or None")
    value = consumer_pb.ConsumerApplication()
    message = value.payload.content.documentMessage
    message.document.CopyFrom(
        _wrap_typed(
            descriptor,
            media_pb.DocumentTransport,
            DocumentTransportVersion,
            ancillary={"pageCount": page_count},
        )
    )
    if file_name is not None:
        message.fileName = file_name
    return value


def decode_document_message(document_message, common: dict) -> Optional[Message]:
    if not document_message.HasField("document"):
        return None
    transport = _unwrap_typed(
        document_message.document, media_pb.DocumentTransport, DocumentTransportVersion
    )
    if transport is None:
        return None
    parsed = _transport_descriptor(transport)
    if parsed is None:
        return None
    descriptor, _thumbnail = parsed
    ancillary = transport.ancillary if transport.HasField("ancillary") else None
    attachment = FileAttachment(
        filename=(
            document_message.fileName
            if document_message.HasField("fileName")
            else ""
        ),
        media=descriptor,
        mimetype=descriptor.mimetype,
        file_length=descriptor.file_length,
        page_count=(
            ancillary.pageCount
            if ancillary is not None and ancillary.HasField("pageCount")
            else None
        ),
    )
    return Message(
        **common,
        message_type=MessageType.FILE,
        attachments=(attachment,),
    )


# -- contact cards -------------------------------------------------------------

def _contact_card(transport) -> ContactAttachment:
    """Read a ``ContactTransport`` into a canonical contact attachment."""
    ancillary = transport.ancillary if transport.HasField("ancillary") else None
    display_name = (
        ancillary.displayName
        if ancillary is not None and ancillary.HasField("displayName")
        else None
    )
    integral = transport.integral if transport.HasField("integral") else None
    branch = integral.WhichOneof("contact") if integral is not None else None
    if branch == "vcard":
        return ContactAttachment(display_name=display_name, vcard=integral.vcard)
    if branch == "downloadableVcard":
        descriptor, _thumbnail = parse_media_transport(integral.downloadableVcard)
        return ContactAttachment(display_name=display_name, media=descriptor)
    return ContactAttachment(display_name=display_name)


def build_contact_card(card: ContactAttachment):
    """Build a ``ContactTransport`` for one contact attachment."""
    if not isinstance(card, ContactAttachment):
        raise TypeError("card must be a ContactAttachment")
    if card.vcard is not None and card.media is not None:
        raise ValueError(
            "a contact card cannot carry both an inline vCard and a blob"
        )
    if card.vcard is None and card.media is None:
        raise ValueError("a contact card needs a vCard or a media descriptor")
    transport = media_pb.ContactTransport()
    if card.display_name is not None:
        transport.ancillary.displayName = card.display_name
    if card.vcard is not None:
        transport.integral.vcard = card.vcard
    else:
        transport.integral.downloadableVcard.CopyFrom(
            build_media_transport(card.media)
        )
    return transport


def build_contact_message(card: ContactAttachment) -> consumer_pb.ConsumerApplication:
    """Build a ``contactMessage`` consumer application."""
    transport = build_contact_card(card)
    value = consumer_pb.ConsumerApplication()
    value.payload.content.contactMessage.contact.CopyFrom(
        wrap(transport, ContactTransportVersion)
    )
    return value


def decode_contact_message(contact_message, common: dict) -> Optional[Message]:
    if not contact_message.HasField("contact"):
        return None
    transport = _unwrap_typed(
        contact_message.contact, media_pb.ContactTransport, ContactTransportVersion
    )
    if transport is None:
        return None
    try:
        card = _contact_card(transport)
    except (MediaContainerError, MediaError):
        return None
    return Message(
        **common,
        message_type=MessageType.CONTACT,
        attachments=(card,),
    )


def build_contacts_array_message(
    cards,
    *,
    display_name: Optional[str] = None,
) -> consumer_pb.ConsumerApplication:
    """Build a ``contactsArrayMessage`` consumer application.

    Each entry is a full contact message with its own ``SubProtocol``; the
    array's ``displayName`` is a separate field on the outer message.
    """
    if not isinstance(cards, (tuple, list)) or not cards:
        raise ValueError("cards must be a non-empty sequence")
    for card in cards:
        if not isinstance(card, ContactAttachment):
            raise TypeError("cards must contain ContactAttachment values")
    if display_name is not None and not isinstance(display_name, str):
        raise TypeError("display_name must be a str or None")
    value = consumer_pb.ConsumerApplication()
    message = value.payload.content.contactsArrayMessage
    if display_name is not None:
        message.displayName = display_name
    for card in cards:
        entry = message.contacts.add()
        entry.contact.CopyFrom(wrap(build_contact_card(card), ContactTransportVersion))
    return value


def decode_contacts_array_message(
    message, common: dict
) -> Optional[Message]:
    if not message.contacts:
        return None
    cards = []
    for entry in message.contacts:
        transport = _unwrap_typed(
            entry.contact, media_pb.ContactTransport, ContactTransportVersion
        )
        if transport is None:
            return None
        try:
            cards.append(_contact_card(transport))
        except (MediaContainerError, MediaError):
            return None
    display_name = message.displayName if message.HasField("displayName") else None
    return Message(
        **common,
        text=display_name,
        message_type=MessageType.CONTACT,
        attachments=tuple(cards),
    )
