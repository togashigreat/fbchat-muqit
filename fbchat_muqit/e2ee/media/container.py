"""``WAMediaTransport`` ⇄ :class:`MediaDescriptor` conversion.

The transport message is the wire shape; the descriptor is the public shape.
Conversion lives here so neither side knows about the other:

* :func:`build_media_transport` — descriptor (+ optional thumbnail) → the
  ``WAMediaTransport`` message that goes inside a per-type transport such as
  ``ImageTransport.Integral.transport``.
* :func:`parse_media_transport` — the reverse, with every field a descriptor
  needs checked explicitly.

The per-type wrappers (``ImageTransport``, ``VideoTransport``, …) are built by
their own milestones; this module only owns the shared inner message, which is
the same for all six.
"""
from __future__ import annotations

from typing import Optional

from ...models.media import MediaDescriptor, ThumbnailDescriptor
from ..armadillo.proto.waMediaTransport import WAMediaTransport_pb2 as media_pb
from .errors import MediaContainerError

__all__ = [
    "clamp_to_400",
    "build_media_transport",
    "parse_media_transport",
    "build_thumbnail",
    "parse_thumbnail",
]


def build_thumbnail(thumbnail: ThumbnailDescriptor) -> media_pb.WAMediaTransport.Ancillary.Thumbnail:
    """Build the ``Ancillary.Thumbnail`` message for one descriptor."""
    if not isinstance(thumbnail, ThumbnailDescriptor):
        raise TypeError("thumbnail must be a ThumbnailDescriptor")
    value = media_pb.WAMediaTransport.Ancillary.Thumbnail()
    value.thumbnailWidth = thumbnail.width
    value.thumbnailHeight = thumbnail.height
    if thumbnail.jpeg_thumbnail is not None:
        value.JPEGThumbnail = thumbnail.jpeg_thumbnail
    if thumbnail.downloadable is not None:
        nested = thumbnail.downloadable
        downloadable = value.downloadableThumbnail
        downloadable.fileSHA256 = nested.file_sha256
        downloadable.fileEncSHA256 = nested.file_enc_sha256
        downloadable.directPath = nested.direct_path
        downloadable.mediaKey = nested.media_key
        if nested.media_key_timestamp is not None:
            downloadable.mediaKeyTimestamp = nested.media_key_timestamp
        if nested.object_id is not None:
            downloadable.objectID = nested.object_id
    return value


def clamp_to_400(width: int, height: int) -> tuple[int, int]:
    """Fit ``(width, height)`` inside a 400-pixel box, preserving aspect ratio.

    Integer division, like the reference: the point is a plausible thumbnail
    size, not an exact scale.
    """
    if width > 400:
        height = height * 400 // width
        width = 400
    if height > 400:
        width = width * 400 // height
        height = 400
    return width, height


def build_media_transport(
    descriptor: MediaDescriptor,
    *,
    thumbnail: Optional[ThumbnailDescriptor] = None,
    thumbnail_size: Optional[tuple[int, int]] = None,
) -> media_pb.WAMediaTransport:
    """Build the inner ``WAMediaTransport`` for one descriptor.

    Presence is set field by field: proto2 distinguishes an absent field from a
    default, and a receiver that reads ``HasField`` would see a zero-length
    ``directPath`` as present if we assigned it unconditionally.

    ``thumbnail_size`` emits the **dimensions-only** thumbnail the reference
    always sends: a ``Thumbnail`` with
    ``thumbnailWidth``/``thumbnailHeight`` clamped to 400 and **no JPEG bytes**.
    The reference's comment is explicit — "This field is extremely required for
    some reason. Messenger iOS & Android will refuse to display the media if
    it's not present. iOS also requires that width and height are non-empty."
    Because no bytes are needed, this requires no image codec.
    """
    if not isinstance(descriptor, MediaDescriptor):
        raise TypeError("descriptor must be a MediaDescriptor")
    value = media_pb.WAMediaTransport()
    integral = value.integral
    integral.fileSHA256 = descriptor.file_sha256
    integral.mediaKey = descriptor.media_key
    integral.fileEncSHA256 = descriptor.file_enc_sha256
    integral.directPath = descriptor.direct_path
    if descriptor.media_key_timestamp is not None:
        integral.mediaKeyTimestamp = descriptor.media_key_timestamp
    ancillary = value.ancillary
    ancillary.fileLength = descriptor.file_length
    ancillary.mimetype = descriptor.mimetype
    if descriptor.object_id is not None:
        ancillary.objectID = descriptor.object_id
    if thumbnail is not None:
        ancillary.thumbnail.CopyFrom(build_thumbnail(thumbnail))
    elif thumbnail_size is not None:
        width, height = thumbnail_size
        clamped_width, clamped_height = clamp_to_400(width, height)
        # The reference falls back to 400x400 when the size is unknown; a zero
        # dimension is the one thing Messenger's clients reject outright.
        ancillary.thumbnail.thumbnailWidth = clamped_width or 400
        ancillary.thumbnail.thumbnailHeight = clamped_height or 400
    return value


def _required(container, name: str, path: str) -> bytes:
    if not container.HasField(name):
        raise MediaContainerError(f"media transport is missing {path}")
    return getattr(container, name)


def parse_thumbnail(
    message: media_pb.WAMediaTransport.Ancillary.Thumbnail,
) -> ThumbnailDescriptor:
    """Read one ``Ancillary.Thumbnail`` into a public descriptor."""
    if not isinstance(message, media_pb.WAMediaTransport.Ancillary.Thumbnail):
        raise TypeError("message must be an Ancillary.Thumbnail")
    downloadable = None
    if message.HasField("downloadableThumbnail"):
        nested = message.downloadableThumbnail
        downloadable = MediaDescriptor(
            direct_path=nested.directPath if nested.HasField("directPath") else "",
            file_sha256=_required(nested, "fileSHA256", "thumbnail.fileSHA256"),
            file_enc_sha256=_required(
                nested, "fileEncSHA256", "thumbnail.fileEncSHA256"
            ),
            file_length=0,
            mimetype="",
            media_key=_required(nested, "mediaKey", "thumbnail.mediaKey"),
            object_id=nested.objectID if nested.HasField("objectID") else None,
            media_key_timestamp=(
                nested.mediaKeyTimestamp
                if nested.HasField("mediaKeyTimestamp") else None
            ),
        )
    return ThumbnailDescriptor(
        width=message.thumbnailWidth if message.HasField("thumbnailWidth") else 0,
        height=message.thumbnailHeight if message.HasField("thumbnailHeight") else 0,
        jpeg_thumbnail=(
            bytes(message.JPEGThumbnail) if message.HasField("JPEGThumbnail") else None
        ),
        downloadable=downloadable,
    )


def parse_media_transport(
    message: media_pb.WAMediaTransport,
) -> tuple[MediaDescriptor, Optional[ThumbnailDescriptor]]:
    """Read one ``WAMediaTransport`` into a descriptor and its thumbnail.

    Raises :class:`MediaContainerError` when a field the descriptor requires is
    absent.  An absent *optional* field stays ``None`` rather than becoming a
    fabricated default.
    """
    if not isinstance(message, media_pb.WAMediaTransport):
        raise TypeError("message must be a WAMediaTransport")
    if not message.HasField("integral"):
        raise MediaContainerError("media transport is missing integral")
    if not message.HasField("ancillary"):
        raise MediaContainerError("media transport is missing ancillary")
    integral = message.integral
    ancillary = message.ancillary
    thumbnail = (
        parse_thumbnail(ancillary.thumbnail) if ancillary.HasField("thumbnail") else None
    )
    descriptor = MediaDescriptor(
        direct_path=integral.directPath if integral.HasField("directPath") else "",
        file_sha256=_required(integral, "fileSHA256", "integral.fileSHA256"),
        file_enc_sha256=_required(integral, "fileEncSHA256", "integral.fileEncSHA256"),
        file_length=ancillary.fileLength if ancillary.HasField("fileLength") else 0,
        mimetype=ancillary.mimetype if ancillary.HasField("mimetype") else "",
        media_key=_required(integral, "mediaKey", "integral.mediaKey"),
        object_id=ancillary.objectID if ancillary.HasField("objectID") else None,
        media_key_timestamp=(
            integral.mediaKeyTimestamp if integral.HasField("mediaKeyTimestamp") else None
        ),
    )
    return descriptor, thumbnail
