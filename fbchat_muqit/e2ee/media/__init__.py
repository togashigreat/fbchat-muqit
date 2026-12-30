"""Encrypted-media infrastructure.

This package knows how to encrypt a blob, upload it, download it and verify it.
It knows **nothing** about message models: the dependency arrow is
``application → media``, never the reverse, so a media message model can hold a
descriptor without dragging an HTTP client or a connection into the public API.

Typical outbound flow::

    encrypted = encrypt_media(plaintext, MediaType.IMAGE)
    conn      = await cache.get()                       # w:m IQ
    upload    = await upload_media(encrypted, http,
                                   host=conn.preferred_host(),
                                   auth=conn.auth, media_type=MediaType.IMAGE)
    descriptor = descriptor_from_upload(encrypted, upload, mimetype="image/jpeg")

Typical inbound flow::

    descriptor, thumbnail = parse_media_transport(inner_transport)
    plaintext = await download_media(descriptor, http,
                                     hosts=conn.hostnames,
                                     media_type=MediaType.IMAGE)

Nothing here logs a media key or a plaintext.
"""
from __future__ import annotations

from .connection import (
    MEDIA_CONN_NAMESPACE,
    MediaConnection,
    MediaConnectionCache,
    MediaHost,
    build_media_conn_iq,
    parse_media_conn,
)
from .container import (
    build_media_transport,
    build_thumbnail,
    parse_media_transport,
    parse_thumbnail,
)
from .crypto import (
    MEDIA_HMAC_LENGTH,
    MEDIA_KEY_LENGTH,
    EncryptedMedia,
    MediaKeys,
    decrypt_media,
    derive_media_keys,
    encrypt_media,
)
from .download import build_download_url, download_media
from .errors import (
    InvalidMediaEncSha256,
    InvalidMediaMac,
    InvalidMediaSha256,
    MediaConnectionError,
    MediaContainerError,
    MediaCryptoError,
    MediaDownloadError,
    MediaError,
    MediaHTTPError,
    MediaKeyError,
    MediaTooShortError,
    MediaUploadError,
)
from .http import AiohttpTransport, DEFAULT_HTTP_TIMEOUT
from .service import MediaService
from .source import MAX_MEDIA_BYTES, MediaSource, read_media_source
from .types import MMS_TYPES, HttpTransport, HttpResponse, MediaType, mms_type_for
from .upload import (
    MEDIA_ORIGIN,
    UPLOAD_PREFIX,
    MediaUploadResult,
    build_upload_url,
    descriptor_from_upload,
    upload_media,
)

__all__ = [
    # types
    "MediaType",
    "MMS_TYPES",
    "mms_type_for",
    "HttpResponse",
    "HttpTransport",
    # crypto
    "MEDIA_KEY_LENGTH",
    "MEDIA_HMAC_LENGTH",
    "MediaKeys",
    "EncryptedMedia",
    "derive_media_keys",
    "encrypt_media",
    "decrypt_media",
    # connection
    "MEDIA_CONN_NAMESPACE",
    "MediaHost",
    "MediaConnection",
    "MediaConnectionCache",
    "build_media_conn_iq",
    "parse_media_conn",
    # upload
    "MEDIA_ORIGIN",
    "UPLOAD_PREFIX",
    "MediaUploadResult",
    "build_upload_url",
    "upload_media",
    "descriptor_from_upload",
    # download
    "build_download_url",
    "download_media",
    # container
    "build_media_transport",
    "parse_media_transport",
    "build_thumbnail",
    "parse_thumbnail",
    # http
    "AiohttpTransport",
    "DEFAULT_HTTP_TIMEOUT",
    # service and sources
    "MediaService",
    "MediaSource",
    "MAX_MEDIA_BYTES",
    "read_media_source",
    # errors
    "MediaError",
    "MediaCryptoError",
    "MediaKeyError",
    "MediaTooShortError",
    "InvalidMediaEncSha256",
    "InvalidMediaMac",
    "InvalidMediaSha256",
    "MediaContainerError",
    "MediaConnectionError",
    "MediaUploadError",
    "MediaDownloadError",
    "MediaHTTPError",
]
