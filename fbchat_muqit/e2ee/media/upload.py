"""Upload one encrypted blob to a Messenger media host.

Mirrors the reference's raw upload with the Messenger branch:

* prefix ``wa-msgr/mms`` instead of ``mms``;
* ``audio`` rewritten to ``ptt``;
* the **last** advertised host, because the primary one does not work for
  Messenger;
* ``Origin``/``Referer`` headers, which the host checks.

Nothing here logs a media key, and the upload body is never placed in an error
message.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlencode

from ...models.media import MediaDescriptor
from .crypto import EncryptedMedia
from .errors import MediaUploadError
from .types import HttpTransport, MediaType, mms_type_for

__all__ = [
    "MEDIA_ORIGIN",
    "UPLOAD_PREFIX",
    "MediaUploadResult",
    "build_upload_url",
    "upload_media",
    "descriptor_from_upload",
]

#: The origin the reference sends.  Messenger accepted the same value for the
#: ``wa-msgr`` prefix in the pinned reference; this is not independently verified
#: against a live Messenger media host yet.
MEDIA_ORIGIN = "https://web.whatsapp.com"

#: Messenger's upload path prefix.
UPLOAD_PREFIX = "wa-msgr/mms"


@dataclass(frozen=True, slots=True)
class MediaUploadResult:
    """What the media host returned, before it becomes a descriptor."""

    direct_path: str
    """Host-relative path the receiver downloads from."""

    object_id: Optional[str] = None
    """The host's object id, when it returned one."""

    url: Optional[str] = None
    """The absolute URL the host reported, when it did."""

    handle: Optional[str] = None
    """The opaque handle the host reported, when it did."""

    raw: bytes = field(repr=False, default=b"")
    """The response body, retained for diagnostics.  Excluded from ``repr()``."""


def _b64url(value: bytes) -> str:
    """URL-safe base64 *with* padding."""
    return base64.urlsafe_b64encode(value).decode("ascii")


def build_upload_url(
    host: str,
    media_type: MediaType,
    token: str,
    *,
    auth: str,
    messenger: bool = True,
    prefix: str = UPLOAD_PREFIX,
) -> str:
    """Build the upload URL for one blob.

    ``token`` is ``base64url(FileEncSHA256)`` and appears both as the final path
    segment and as a query parameter — that duplication is what the reference
    sends, not an accident of this implementation.
    """
    for value, name in ((host, "host"), (token, "token"), (auth, "auth")):
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} must be a non-empty str")
    mms_type = mms_type_for(media_type, messenger=messenger)
    query = urlencode({"auth": auth, "token": token})
    return f"https://{host}/{prefix}/{mms_type}/{token}?{query}"


def _headers() -> dict[str, str]:
    return {"Origin": MEDIA_ORIGIN, "Referer": MEDIA_ORIGIN + "/"}


def _parse_response(raw: bytes) -> MediaUploadResult:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MediaUploadError("upload response is not valid JSON") from exc
    if not isinstance(value, dict):
        raise MediaUploadError("upload response is not a JSON object")
    direct_path = value.get("direct_path")
    if not isinstance(direct_path, str) or not direct_path:
        raise MediaUploadError("upload response carries no direct_path")
    object_id = value.get("object_id")
    url = value.get("url")
    handle = value.get("handle")
    return MediaUploadResult(
        direct_path=direct_path,
        object_id=object_id if isinstance(object_id, str) and object_id else None,
        url=url if isinstance(url, str) and url else None,
        handle=handle if isinstance(handle, str) and handle else None,
        raw=raw,
    )


async def upload_media(
    encrypted: EncryptedMedia,
    http: HttpTransport,
    *,
    host: str,
    auth: str,
    media_type: MediaType,
    messenger: bool = True,
    prefix: str = UPLOAD_PREFIX,
) -> MediaUploadResult:
    """POST one encrypted blob and parse the host's response.

    The caller supplies ``host`` and ``auth`` from a
    :class:`~fbchat_muqit.e2ee.media.connection.MediaConnection`; this function
    does not fetch one, so the cache stays owned by one object.
    """
    if not isinstance(encrypted, EncryptedMedia):
        raise TypeError("encrypted must be an EncryptedMedia")
    token = _b64url(encrypted.file_enc_sha256)
    url = build_upload_url(
        host, media_type, token, auth=auth, messenger=messenger, prefix=prefix
    )
    response = await http.post(url, data=encrypted.body, headers=_headers())
    if response.status != 200:
        # The body is deliberately not echoed: a failed host may still have
        # consumed part of the blob.
        raise MediaUploadError(
            f"media upload failed with status {response.status}"
        )
    return _parse_response(response.body)


def descriptor_from_upload(
    encrypted: EncryptedMedia,
    upload: MediaUploadResult,
    *,
    mimetype: str,
    media_key_timestamp: Optional[int] = None,
) -> MediaDescriptor:
    """Combine the local crypto result and the host response into a descriptor.

    This is the value a media transport carries and a receiver downloads from;
    it is also what a caller sees as ``message.media``.
    """
    if not isinstance(encrypted, EncryptedMedia):
        raise TypeError("encrypted must be an EncryptedMedia")
    if not isinstance(upload, MediaUploadResult):
        raise TypeError("upload must be a MediaUploadResult")
    return MediaDescriptor(
        direct_path=upload.direct_path,
        file_sha256=encrypted.file_sha256,
        file_enc_sha256=encrypted.file_enc_sha256,
        file_length=encrypted.file_length,
        mimetype=mimetype,
        media_key=encrypted.media_key,
        object_id=upload.object_id,
        media_key_timestamp=media_key_timestamp,
    )
