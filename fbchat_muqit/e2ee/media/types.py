"""Media type vocabulary and the HTTP seam.

Two things live here that the rest of the media layer shares:

* :class:`MediaType` — the eight HKDF ``info`` strings from the reference.
  These strings are **key material inputs**, not labels:
  changing one silently changes every derived key, so they are spelled exactly
  as the reference spells them.
* :class:`HttpTransport` — the seam upload and download talk through.  Keeping
  it a protocol means the whole media path is testable offline with a fake that
  never opens a socket.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional, Protocol

__all__ = [
    "MediaType",
    "MMS_TYPES",
    "mms_type_for",
    "HttpResponse",
    "HttpTransport",
]


class MediaType(str, Enum):
    """The HKDF ``info`` string for one media category."""

    IMAGE = "WhatsApp Image Keys"
    """Images, and message stickers (the reference maps both to ``MediaImage``)."""

    VIDEO = "WhatsApp Video Keys"
    """Video, including GIFs sent as video."""

    AUDIO = "WhatsApp Audio Keys"
    """Audio attachments and voice notes."""

    DOCUMENT = "WhatsApp Document Keys"
    """File attachments."""

    HISTORY = "WhatsApp History Keys"
    """History-sync blobs.  Not used by this client yet."""

    APP_STATE = "WhatsApp App State Keys"
    """App-state blobs.  Not used by this client yet."""

    STICKER_PACK = "WhatsApp Sticker Pack Keys"
    """Sticker *packs*, as distinct from a sticker sent in a message."""

    LINK_THUMBNAIL = "WhatsApp Link Thumbnail Keys"
    """Link-preview thumbnails."""


#: Media category → the ``mms-type`` path segment.
MMS_TYPES: dict[MediaType, str] = {
    MediaType.IMAGE: "image",
    MediaType.VIDEO: "video",
    MediaType.AUDIO: "audio",
    MediaType.DOCUMENT: "document",
    MediaType.HISTORY: "md-msg-hist",
    MediaType.APP_STATE: "md-app-state",
    MediaType.STICKER_PACK: "sticker-pack",
    MediaType.LINK_THUMBNAIL: "thumbnail-link",
}

#: Messenger's upload endpoint accepts only voice messages, so an audio upload
#: is rewritten to ``ptt``.  This applies to *uploads*
#: only; a download keeps ``audio``.
MESSENGER_UPLOAD_OVERRIDES: dict[str, str] = {"audio": "ptt"}


def mms_type_for(media_type: MediaType, *, messenger: bool = True) -> str:
    """The ``mms-type`` string for one media category.

    ``messenger=True`` (the default for this library) rewrites ``audio`` to
    ``ptt`` on the upload path, matching the reference's Messenger branch.
    Downloads are unaffected because the override only exists on the upload path.
    """
    if not isinstance(media_type, MediaType):
        raise TypeError("media_type must be a MediaType")
    value = MMS_TYPES[media_type]
    if messenger:
        value = MESSENGER_UPLOAD_OVERRIDES.get(value, value)
    return value


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """A minimal HTTP response: status and body, nothing else."""

    status: int
    body: bytes


class HttpTransport(Protocol):
    """The HTTP operations the media layer needs.

    Deliberately two methods and no streaming: the first implementation holds
    the whole blob in memory, which bounds the supported file size and is
    documented as such.  Streaming is a later optimisation, not a behaviour
    change.
    """

    async def post(
        self,
        url: str,
        *,
        data: bytes,
        headers: Optional[Mapping[str, str]] = None,
    ) -> HttpResponse: ...

    async def get(
        self,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
    ) -> HttpResponse: ...
