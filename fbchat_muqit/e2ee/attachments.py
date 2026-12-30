"""High-level outbound media API.

These functions compose the pieces: read the caller's source, encrypt and upload
it, build the consumer application for its type, and hand it to the existing E2EE
send pipeline.  They own no connection and no state, so they are testable with a
fake orchestrator and a fake :class:`~fbchat_muqit.e2ee.media.MediaService`.

Inbound is deliberately *not* symmetric: a received message carries a descriptor
and the caller downloads explicitly, because a library must not fetch bytes on
the user's behalf merely because a message arrived.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Tuple

from ..models.attachment import AttachmentType, ContactAttachment
from ..models.media import MediaDescriptor, ThumbnailDescriptor
from .application.xma_shares import (
    build_contact_share,
    build_image_preview,
    build_location_share,
)
from .application.media_messages import (
    build_audio_message,
    build_contact_message,
    build_document_message,
    build_image_message,
    build_location_message,
    build_sticker_message,
    build_video_message,
)
from .media.image_info import guess_image_mimetype, image_dimensions
from .media.video_info import VideoInfoError, guess_video_mimetype, video_info
from .media.service import MediaService
from .media.source import MediaSource, read_media_source
from .media.types import MediaType
from ..utils.utils import generate_offline_threading_id

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .send_orchestration import E2EESendOrchestrator, OrchestratedSend

__all__ = [
    "attachment_kind",
    "coerce_attachment_type",
    "send_image",
    "send_sticker",
    "send_video",
    "send_gif",
    "send_audio",
    "send_document",
    "send_contact",
    "send_location",
    "send_contact_share",
    "send_location_share",
    "send_media_group",
    "download_media",
]


_LEGACY_ATTACHMENT_TYPES = {
    "image": AttachmentType.IMAGE,
    "photo": AttachmentType.IMAGE,
    "picture": AttachmentType.IMAGE,
    "video": AttachmentType.VIDEO,
    "gif": AttachmentType.GIF,
    "sticker": AttachmentType.STICKER,
    "audio": AttachmentType.AUDIO,
    "voice": AttachmentType.AUDIO,
    "ptt": AttachmentType.AUDIO,
    "document": AttachmentType.FILE,
    "file": AttachmentType.FILE,
    "contact": AttachmentType.CONTACT,
    "vcard": AttachmentType.CONTACT,
    "location": AttachmentType.LOCATION,
    "contact_share": AttachmentType.CONTACT_SHARE,
    "contactshare": AttachmentType.CONTACT_SHARE,
    "location_share": AttachmentType.LOCATION_SHARE,
    "locationshare": AttachmentType.LOCATION_SHARE,
}


def coerce_attachment_type(media_type) -> AttachmentType:
    """Normalise an :class:`AttachmentType` or legacy kind string to the enum."""
    if isinstance(media_type, AttachmentType):
        return media_type
    if isinstance(media_type, str):
        raw = media_type.strip()
        key = raw.lower().replace("-", "_")
        alias = _LEGACY_ATTACHMENT_TYPES.get(key)
        if alias is not None:
            return alias
        try:
            return AttachmentType[raw.upper()]
        except KeyError:
            pass
        try:
            return AttachmentType(raw)
        except ValueError:
            pass
        for member in AttachmentType:
            if member.value.lower() == raw.lower():
                return member
    raise ValueError(
        f"unsupported media_type {media_type!r}; expected an AttachmentType"
    )


def attachment_kind(media_type) -> str:
    """Return the helper key for a supported outbound AttachmentType."""
    attachment_type = coerce_attachment_type(media_type)
    kinds = {
        AttachmentType.IMAGE: "image",
        AttachmentType.VIDEO: "video",
        AttachmentType.GIF: "gif",
        AttachmentType.STICKER: "sticker",
        AttachmentType.AUDIO: "audio",
        AttachmentType.FILE: "document",
        AttachmentType.CONTACT: "contact",
        AttachmentType.LOCATION: "location",
        AttachmentType.CONTACT_SHARE: "contact_share",
        AttachmentType.LOCATION_SHARE: "location_share",
    }
    try:
        return kinds[attachment_type]
    except KeyError as exc:
        raise ValueError(
            f"unsupported media_type {attachment_type!r}; expected one of "
            f"{sorted(t.name for t in kinds)}"
        ) from exc


def _caption_association_metadata(media_group_id: str) -> str:
    """Build Meta's ``readonlyMetadataDataclass`` for a caption+media pair.

    Official clients send the caption text and the media as two encrypted
    messages in the same send action, linked both by this JSON
    ``media_caption_association`` on each message and by the media message's
    ``groupID``/``groupSize``/``groupIndex`` metadata.  Clients use those
    fields to render one combined media+caption message instead of two
    unrelated messages.
    """
    return (
        '{"ai_bot_summon_metadata":{'
        '"is_e2ee_summon_message":false,'
        '"thread_session_id":null,'
        '"is_subsequent_send":false,'
        '"entrypoint":null'
        '},"media_caption_association":{"media_group_id":'
        + json.dumps(media_group_id, separators=(",", ":"))
        + "}}"
    )


async def _send_caption_text(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    caption: str,
    *,
    own_jid,
    own_devices: Tuple,
    extra_devices: Tuple,
    bundles,
    readonly_metadata: str,
    mentions=None,
) -> "OrchestratedSend":
    """Send the caption text half of a media+caption pair.

    Messenger's web client decodes ``imageMessage``/``videoMessage`` by
    reading only the media branch and ignores the protobuf ``caption`` field;
    official clients therefore send the caption as a text message paired with
    the media message.  ``readonly_metadata`` carries the association that
    makes clients render the pair as one message.
    """
    from .application.text_messages import build_text_message

    consumer = build_text_message(caption, mentions=mentions)
    return await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
        readonly_metadata=readonly_metadata,
    )


def _validate_caption_mentions(caption, mentions) -> None:
    if caption is not None and not isinstance(caption, str):
        raise TypeError("caption must be a str or None")
    if mentions and not caption:
        raise ValueError("mentions require a non-empty caption")
    if mentions is not None:
        from .application.text_messages import build_text_message

        build_text_message(caption or "", mentions=mentions)


async def send_image(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    source: MediaSource,
    *,
    caption: Optional[str] = None,
    mimetype: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    thumbnail: Optional[ThumbnailDescriptor] = None,
    mentions=None,
    quoted=None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Upload an image and send it to ``recipient``.

    ``source`` may be bytes, a file-like object or a path.  Dimensions and MIME
    type are read from the image header when not supplied; an unrecognised
    format raises :class:`~fbchat_muqit.e2ee.media.image_info.ImageInfoError`
    rather than sending a message Messenger cannot render.

    ``caption`` is sent with the image as a paired media+caption action:
    the caption text message is sent first with caption-association metadata,
    then the image message carries the matching media group fields.  Messenger
    web ignores the protobuf image caption field, and the association metadata
    makes clients render the pair as one image+caption message.

    ``thumbnail`` is optional.  This client cannot *generate* a JPEG thumbnail
    (that needs an image codec it does not depend on), so a caller who wants a
    rendered preview should supply one.  The transport still carries non-empty
    dimensions, which is the part Messenger requires unconditionally.

    Pass a real picture.  A 1x1 (or otherwise degenerate) image is accepted by
    the protocol and delivered intact, but it renders as a blank bubble: there
    is nothing to see and its clamped thumbnail is 1x1.  That is a property of
    the source, not missing metadata -- dimensions, MIME type, length and the
    dimensions-only thumbnail are always written for every upload.
    """
    plaintext = read_media_source(source)
    _validate_caption_mentions(caption, mentions)
    if mimetype is None:
        mimetype = guess_image_mimetype(plaintext)
    if width is None or height is None:
        detected_width, detected_height = image_dimensions(plaintext)
        width = detected_width if width is None else width
        height = detected_height if height is None else height

    descriptor = await service.upload(plaintext, MediaType.IMAGE, mimetype)
    consumer = build_image_message(
        descriptor,
        width=width,
        height=height,
        thumbnail=thumbnail,
    )
    group_id = None
    readonly_metadata = None
    if caption:
        group_id = generate_offline_threading_id()
        readonly_metadata = _caption_association_metadata(group_id)
        await _send_caption_text(
            orchestrator,
            recipient,
            caption,
            own_jid=own_jid,
            own_devices=own_devices,
            extra_devices=extra_devices,
            bundles=bundles,
            readonly_metadata=readonly_metadata,
            mentions=mentions,
        )
    sent = await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
        quoted=quoted,
        readonly_metadata=readonly_metadata,
        group_id=group_id,
        group_size=1 if group_id is not None else None,
        group_index=0 if group_id is not None else None,
    )
    return sent


async def _prepare_media_group_payload(
    service: MediaService, media_type: AttachmentType, source, options: dict
) -> bytes:
    """Upload one item and return its serialized ConsumerApplication."""
    opts = dict(options or {})
    if isinstance(media_type, str) and media_type.strip().lower().replace("-", "_") in (
        "voice",
        "ptt",
    ):
        opts.setdefault("ptt", True)
    attachment_type = coerce_attachment_type(media_type)
    if attachment_type is AttachmentType.IMAGE:
        plaintext = read_media_source(source)
        mimetype = opts.pop("mimetype", None) or guess_image_mimetype(plaintext)
        width = opts.pop("width", None)
        height = opts.pop("height", None)
        if width is None or height is None:
            detected_width, detected_height = image_dimensions(plaintext)
            width = detected_width if width is None else width
            height = detected_height if height is None else height
        thumbnail = opts.pop("thumbnail", None)
        if opts:
            raise TypeError(f"unsupported image options: {sorted(opts)}")
        descriptor = await service.upload(plaintext, MediaType.IMAGE, mimetype)
        consumer = build_image_message(
            descriptor, width=width, height=height, thumbnail=thumbnail
        )
    elif attachment_type in (AttachmentType.VIDEO, AttachmentType.GIF):
        plaintext = read_media_source(source)
        gif_playback = attachment_type is AttachmentType.GIF or bool(opts.pop("gif_playback", False))
        width = opts.pop("width", None)
        height = opts.pop("height", None)
        seconds = opts.pop("seconds", None)
        thumbnail = opts.pop("thumbnail", None)
        if gif_playback:
            if width is None or height is None:
                detected_width, detected_height = image_dimensions(plaintext)
                width = detected_width if width is None else width
                height = detected_height if height is None else height
            if seconds is None:
                seconds = 0
            if "mimetype" in opts:
                mimetype = opts.pop("mimetype") or "image/gif"
            else:
                mimetype = "image/gif"
        else:
            if width is None or height is None or seconds is None:
                info = video_info(plaintext)
                width = info.width if width is None else width
                height = info.height if height is None else height
                seconds = info.seconds if seconds is None else seconds
            if "mimetype" in opts:
                mimetype = opts.pop("mimetype")
            else:
                try:
                    mimetype = guess_video_mimetype(plaintext)
                except VideoInfoError:
                    mimetype = "video/mp4"
        if opts:
            raise TypeError(f"unsupported video options: {sorted(opts)}")
        descriptor = await service.upload(plaintext, MediaType.VIDEO, mimetype)
        consumer = build_video_message(
            descriptor,
            width=width,
            height=height,
            seconds=seconds,
            gif_playback=gif_playback,
            thumbnail=thumbnail,
        )
    elif attachment_type is AttachmentType.STICKER:
        plaintext = read_media_source(source)
        mimetype = opts.pop("mimetype", None) or guess_image_mimetype(plaintext)
        width = opts.pop("width", None)
        height = opts.pop("height", None)
        if width is None or height is None:
            detected_width, detected_height = image_dimensions(plaintext)
            width = detected_width if width is None else width
            height = detected_height if height is None else height
        animated = bool(opts.pop("animated", False))
        thumbnail = opts.pop("thumbnail", None)
        if opts:
            raise TypeError(f"unsupported sticker options: {sorted(opts)}")
        descriptor = await service.upload(plaintext, MediaType.IMAGE, mimetype)
        consumer = build_sticker_message(
            descriptor,
            width=width,
            height=height,
            animated=animated,
            thumbnail=thumbnail,
        )
    elif attachment_type is AttachmentType.AUDIO:
        plaintext = read_media_source(source)
        mimetype = opts.pop("mimetype", None) or "audio/ogg"
        seconds = opts.pop("seconds", 0)
        ptt = bool(opts.pop("ptt", False))
        if opts:
            raise TypeError(f"unsupported audio options: {sorted(opts)}")
        descriptor = await service.upload(plaintext, MediaType.AUDIO, mimetype)
        consumer = build_audio_message(descriptor, seconds=seconds, ptt=ptt)
    elif attachment_type is AttachmentType.FILE:
        plaintext = read_media_source(source)
        file_name = opts.pop("file_name", None)
        if file_name is None and isinstance(source, (str, os.PathLike)):
            file_name = Path(source).name
        mimetype = opts.pop("mimetype", None) or "application/octet-stream"
        page_count = opts.pop("page_count", None)
        if opts:
            raise TypeError(f"unsupported document options: {sorted(opts)}")
        descriptor = await service.upload(plaintext, MediaType.DOCUMENT, mimetype)
        consumer = build_document_message(
            descriptor, file_name=file_name, page_count=page_count
        )
    else:
        raise ValueError(f"unsupported media_type {attachment_type!r}")
    return consumer.SerializeToString(deterministic=True)


async def send_media_group(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    items,
    *,
    caption: Optional[str] = None,
    mentions=None,
    quoted=None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Send one or more media items as one grouped E2EE send action.

    Each item is ``(kind, source, options)``.  All uploads are completed before
    any message is sent.  A caption is sent as the first paired text message;
    the media messages share a generated media group id with sequential
    ``groupIndex`` and ``groupSize`` metadata, matching Messenger's multi-media
    wire shape.  Returns the first media message's send result.
    """
    prepared_items = tuple(items)
    if not prepared_items:
        raise ValueError("at least one media item is required")
    _validate_caption_mentions(caption, mentions)
    prepared: list[bytes] = []
    for item in prepared_items:
        try:
            kind, source, options = item
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "each media item must be (kind, source, options)"
            ) from exc
        prepared.append(
            await _prepare_media_group_payload(service, kind, source, options)
        )
    group_id = None
    association = None
    if caption or len(prepared) > 1:
        group_id = generate_offline_threading_id()
    if caption:
        association = _caption_association_metadata(group_id)
        await _send_caption_text(
            orchestrator,
            recipient,
            caption,
            own_jid=own_jid,
            own_devices=own_devices,
            extra_devices=extra_devices,
            bundles=bundles,
            readonly_metadata=association,
            mentions=mentions,
        )
    results = []
    for index, payload in enumerate(prepared):
        results.append(
            await orchestrator.send(
                recipient,
                payload,
                own_jid=own_jid,
                own_devices=own_devices,
                extra_devices=extra_devices,
                bundles=bundles,
                quoted=quoted if index == 0 else None,
                readonly_metadata=association,
                group_id=group_id,
                group_size=len(prepared) if group_id is not None else None,
                group_index=index if group_id is not None else None,
            )
        )
    return results[0]


async def download_media(
    service: MediaService,
    descriptor: MediaDescriptor,
    *,
    media_type: MediaType = MediaType.IMAGE,
) -> bytes:
    """Download and verify the blob a descriptor names.

    Explicit by design: nothing calls this automatically when a message arrives.
    """
    return await service.download(descriptor, media_type)


async def send_sticker(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    source: MediaSource,
    *,
    animated: bool = False,
    mimetype: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    thumbnail: Optional[ThumbnailDescriptor] = None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Upload a sticker and send it.

    Stickers use the **image** media keys, not ``MediaStickerPack``: the latter is
    for sticker packs.  Dimensions come from the WebP/PNG header when omitted.
    """
    plaintext = read_media_source(source)
    if mimetype is None:
        mimetype = guess_image_mimetype(plaintext)
    if width is None or height is None:
        detected_width, detected_height = image_dimensions(plaintext)
        width = detected_width if width is None else width
        height = detected_height if height is None else height
    descriptor = await service.upload(plaintext, MediaType.IMAGE, mimetype)
    consumer = build_sticker_message(
        descriptor, width=width, height=height, animated=animated, thumbnail=thumbnail
    )
    return await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
    )


async def send_video(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    source: MediaSource,
    *,
    width: Optional[int] = None,
    height: Optional[int] = None,
    seconds: Optional[int] = None,
    gif_playback: bool = False,
    caption: Optional[str] = None,
    mimetype: Optional[str] = None,
    thumbnail: Optional[ThumbnailDescriptor] = None,
    mentions=None,
    quoted=None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Upload a video (or a GIF) and send it.

    ``width``, ``height`` and ``seconds`` are read from the container header when
    omitted: ``moov/mvhd`` for the duration and ``moov/trak/tkhd`` for the display
    size, the same way ``image_info`` reads image headers.  Supplying them
    explicitly overrides the parser, which matters for a fragmented MP4 whose
    ``moov`` is absent.

    A GIF is ``gif_playback=True``; its media type stays video, per the
    reference's Facebook quirk.  A GIF has no ``mvhd``, so its dimensions come
    from the GIF header and ``seconds`` defaults to 0 when omitted.

    ``caption`` is sent as a paired media+caption action before the video
    message, for the same web-client reason as :func:`send_image`.
    """
    plaintext = read_media_source(source)
    _validate_caption_mentions(caption, mentions)
    if gif_playback:
        if width is None or height is None:
            detected_width, detected_height = image_dimensions(plaintext)
            width = detected_width if width is None else width
            height = detected_height if height is None else height
        if seconds is None:
            seconds = 0
        if mimetype is None:
            mimetype = "image/gif"
    else:
        if width is None or height is None or seconds is None:
            info = video_info(plaintext)
            width = info.width if width is None else width
            height = info.height if height is None else height
            seconds = info.seconds if seconds is None else seconds
        if mimetype is None:
            try:
                mimetype = guess_video_mimetype(plaintext)
            except VideoInfoError:
                # A caller who supplied every value may be sending bytes this
                # parser cannot identify; the reference default still applies.
                mimetype = "video/mp4"
    descriptor = await service.upload(plaintext, MediaType.VIDEO, mimetype)
    consumer = build_video_message(
        descriptor,
        width=width,
        height=height,
        seconds=seconds,
        gif_playback=gif_playback,
        thumbnail=thumbnail,
    )
    group_id = None
    readonly_metadata = None
    if caption:
        group_id = generate_offline_threading_id()
        readonly_metadata = _caption_association_metadata(group_id)
        await _send_caption_text(
            orchestrator,
            recipient,
            caption,
            own_jid=own_jid,
            own_devices=own_devices,
            extra_devices=extra_devices,
            bundles=bundles,
            readonly_metadata=readonly_metadata,
            mentions=mentions,
        )
    sent = await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
        quoted=quoted,
        readonly_metadata=readonly_metadata,
        group_id=group_id,
        group_size=1 if group_id is not None else None,
        group_index=0 if group_id is not None else None,
    )
    return sent


async def send_gif(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    source: MediaSource,
    **kwargs,
) -> "OrchestratedSend":
    """Send a GIF.  A GIF is a video message with ``gif_playback=True``."""
    kwargs["gif_playback"] = True
    return await send_video(orchestrator, service, recipient, source, **kwargs)


async def send_audio(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    source: MediaSource,
    *,
    seconds: int,
    ptt: bool = False,
    mimetype: Optional[str] = None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Upload audio and send it.

    ``ptt=True`` marks a voice note.  Messenger's upload path only accepts voice
    messages, so the media layer rewrites ``audio`` to ``ptt`` on upload;
    whether an ordinary audio file renders is **LIVE VALIDATION REQUIRED**
    (research question R5).
    """
    plaintext = read_media_source(source)
    if mimetype is None:
        mimetype = "audio/ogg"
    descriptor = await service.upload(plaintext, MediaType.AUDIO, mimetype)
    consumer = build_audio_message(descriptor, seconds=seconds, ptt=ptt)
    return await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
    )


async def send_document(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    source: MediaSource,
    *,
    file_name: Optional[str] = None,
    mimetype: Optional[str] = None,
    page_count: Optional[int] = None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Upload a file and send it as a document.

    ``file_name`` defaults to the source's basename when the source is a path.
    """
    plaintext = read_media_source(source)
    if file_name is None and isinstance(source, (str, os.PathLike)):
        file_name = Path(source).name
    if mimetype is None:
        mimetype = "application/octet-stream"
    descriptor = await service.upload(plaintext, MediaType.DOCUMENT, mimetype)
    consumer = build_document_message(
        descriptor, file_name=file_name, page_count=page_count
    )
    return await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
    )


async def send_contact(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    vcard: str,
    *,
    display_name: Optional[str] = None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Send an inline vCard contact card.

    ``service`` is accepted for signature symmetry with the other send helpers
    but is not used: an inline vCard carries no blob.  A downloadable-vCard card
    is supported by :func:`build_contact_message` for callers that already have a
    descriptor; this helper deliberately does not guess the media type for one.
    """
    if not isinstance(vcard, str) or not vcard:
        raise ValueError("vcard must be a non-empty str")
    consumer = build_contact_message(
        ContactAttachment(display_name=display_name, vcard=vcard)
    )
    return await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
    )


async def send_location(
    orchestrator: "E2EESendOrchestrator",
    service: MediaService,
    recipient,
    latitude: float,
    longitude: float,
    *,
    name: Optional[str] = None,
    address: Optional[str] = None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Send an inline location.

    ``service`` is accepted for signature symmetry with the other send helpers
    but is not used: a plain location carries its coordinates inline and has no
    uploaded blob.  Coordinates are range-checked by
    :func:`build_location_message` before anything is sent.
    """
    consumer = build_location_message(
        latitude, longitude, name=name, address=address
    )
    return await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
    )


async def send_contact_share(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    profile_id: str | int,
    display_name: str,
    *,
    service: MediaService | None = None,
    preview: bytes | None = None,
    subtitle: str = "Facebook",
    previews=None,
    message_text: str = "",
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Share a Facebook profile the way Messenger's "Share contact" does.

    This is an Armadillo XMA message (``MSG_CONTACT``), not the WhatsApp vCard
    ``ContactMessage`` branch; the Messenger UI only renders the former.  ``preview``
    is an optional profile-picture image; when given with ``service`` it is
    uploaded and attached as the card's thumbnail.
    """
    if preview is not None:
        previews = await _upload_preview(service, preview, previews)
    payload = build_contact_share(
        profile_id,
        display_name,
        subtitle=subtitle,
        previews=previews,
        message_text=message_text,
    )
    return await orchestrator.send(
        recipient,
        payload,
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
        sub_protocol="armadillo",
        sub_protocol_version=1,
    )


async def send_location_share(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    latitude: float,
    longitude: float,
    *,
    service: MediaService | None = None,
    preview: bytes | None = None,
    title: str = "Pinned Location",
    subtitle: Optional[str] = None,
    previews=None,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Share a pinned location the way Messenger does.

    This is an Armadillo XMA message (``MSG_LOCATION_SHARING_V2``) carrying
    ``messenger://location_share?lat=…&long=…``; the Messenger UI only renders
    this form, not the WhatsApp ``LocationMessage``.  ``preview`` is a map
    image; the Messenger app shows "Waiting for this message" for a location
    share without one, so pass a map image (with ``service``) for app rendering.
    """
    if preview is not None:
        previews = await _upload_preview(service, preview, previews)
    payload = build_location_share(
        latitude, longitude, title=title, subtitle=subtitle, previews=previews
    )
    return await orchestrator.send(
        recipient,
        payload,
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
        sub_protocol="armadillo",
        sub_protocol_version=1,
    )


async def _upload_preview(service, image: bytes, previews):
    """Upload ``image`` and return a preview tuple for the XMA builders."""
    if service is None:
        raise ValueError("service is required to upload a preview image")
    if not isinstance(image, bytes) or not image:
        raise ValueError("preview must be non-empty image bytes")
    width, height = image_dimensions(image)
    mimetype = guess_image_mimetype(image)
    descriptor = await service.upload(image, MediaType.IMAGE, mimetype)
    extra = build_image_preview(descriptor, width, height)
    return (*tuple(previews or ()), extra)
