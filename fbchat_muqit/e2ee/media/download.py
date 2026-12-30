"""Download and verify one encrypted blob from Messenger media hosts.

Mirrors ``DownloadMediaWithPath``/``downloadAndDecrypt``::

    GET https://<host><directPath>&hash=<b64url(FileEncSHA256)>&mms-type=<mmsType>&__wa-mms=

The ``&`` join is not a typo: ``directPath`` already carries a query string, so
the parameters are appended to it rather than started with ``?``.

Host failover follows the reference.  A **hash mismatch** stops the loop — the
blob is wrong on that host and would be wrong on the next one, because the
expected hash came from the message.  A 403/404/410 stops it too.  Everything
else (transport error, 5xx, MAC failure) is retried against the next host.

Downloads are always explicit: nothing in the receive path calls this.
"""
from __future__ import annotations

import base64
from typing import Optional

from ...models.media import MediaDescriptor
from .crypto import decrypt_media
from .errors import (
    InvalidMediaSha256,
    MediaDownloadError,
    MediaError,
    MediaHTTPError,
)
from .types import HttpTransport, MediaType, mms_type_for

__all__ = ["build_download_url", "download_media", "TERMINAL_DOWNLOAD_STATUSES"]

#: Statuses the reference treats as "this blob will not become available":
#: stop trying other hosts.
TERMINAL_DOWNLOAD_STATUSES = frozenset({403, 404, 410})


def _b64url(value: bytes) -> str:
    """URL-safe base64 *with* padding."""
    return base64.urlsafe_b64encode(value).decode("ascii")


def build_download_url(
    host: str,
    direct_path: str,
    file_enc_sha256: bytes,
    media_type: MediaType,
    *,
    messenger: bool = True,
) -> str:
    """Build the download URL for one descriptor.

    ``messenger`` is accepted for symmetry with upload but does **not** rewrite
    ``audio`` to ``ptt``: that override exists only on the upload path.
    """
    if not isinstance(host, str) or not host:
        raise ValueError("host must be a non-empty str")
    if not isinstance(direct_path, str) or not direct_path.startswith("/"):
        raise ValueError("direct_path must be an absolute path starting with '/'")
    if not isinstance(file_enc_sha256, bytes) or len(file_enc_sha256) != 32:
        raise ValueError("file_enc_sha256 must be 32 bytes")
    mms_type = mms_type_for(media_type, messenger=False)
    token = _b64url(file_enc_sha256)
    return (
        f"https://{host}{direct_path}"
        f"&hash={token}&mms-type={mms_type}&__wa-mms="
    )


def _headers() -> dict[str, str]:
    return {"Origin": "https://web.whatsapp.com", "Referer": "https://web.whatsapp.com/"}


async def download_media(
    descriptor: MediaDescriptor,
    http: HttpTransport,
    *,
    hosts: tuple[str, ...],
    media_type: MediaType,
    messenger: bool = True,
) -> bytes:
    """Fetch, verify and decrypt one blob, trying each host in order.

    Returns the plaintext.  Raises :class:`MediaDownloadError` carrying the last
    failure when every host fails; an integrity failure that proves the blob is
    wrong is raised directly, because another host cannot fix it.
    """
    if not isinstance(descriptor, MediaDescriptor):
        raise TypeError("descriptor must be a MediaDescriptor")
    if not isinstance(media_type, MediaType):
        raise TypeError("media_type must be a MediaType")
    if not hosts:
        raise MediaDownloadError("no media hosts to try")

    last_error: Optional[BaseException] = None
    for index, host in enumerate(hosts):
        url = build_download_url(
            host, descriptor.direct_path, descriptor.file_enc_sha256, media_type,
            messenger=messenger,
        )
        try:
            response = await http.get(url, headers=_headers())
            if response.status != 200:
                error = MediaHTTPError(response.status, url)
                if response.status in TERMINAL_DOWNLOAD_STATUSES:
                    raise error
                last_error = error
                continue
            return decrypt_media(
                response.body,
                media_key=descriptor.media_key,
                media_type=media_type,
                file_sha256=descriptor.file_sha256,
                file_enc_sha256=descriptor.file_enc_sha256,
            )
        except (InvalidMediaSha256, MediaHTTPError) as exc:
            if isinstance(exc, MediaHTTPError) and exc.status not in TERMINAL_DOWNLOAD_STATUSES:
                last_error = exc
                continue
            # The blob is definitively wrong, or the server says it will never
            # exist.  Another host cannot change either answer.
            raise
        except MediaError as exc:
            last_error = exc
            if index >= len(hosts) - 1:
                break
    raise MediaDownloadError(
        f"failed to download media from {len(hosts)} host(s): {last_error}"
    ) from last_error
