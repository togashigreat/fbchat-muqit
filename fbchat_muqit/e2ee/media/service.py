"""One object that owns the media connection cache and the HTTP transport.

Upload and download each need three things: the ``w:m`` media connection, an
HTTP transport, and the crypto.  Bundling them here means a caller constructs
one object per connection and every media message reuses the same cached hosts
and the same HTTP session, instead of fetching ``media_conn`` once per file.

The class performs no message work: it returns a
:class:`~fbchat_muqit.models.media.MediaDescriptor` from an upload and plaintext
from a download.  Building a message from either is the caller's job.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from ...models.media import MediaDescriptor
from .connection import MediaConnectionCache, RequestSeam
from .crypto import encrypt_media
from .download import download_media as _download_media
from .errors import MediaUploadError
from .http import AiohttpTransport
from .types import HttpTransport, MediaType
from .upload import descriptor_from_upload, upload_media

__all__ = ["MediaService"]


class MediaService:
    """Upload and download media over one connection."""

    def __init__(
        self,
        request: RequestSeam,
        http: Optional[HttpTransport] = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        messenger: bool = True,
    ) -> None:
        self._http = http if http is not None else AiohttpTransport()
        self._owns_http = http is None
        self._connections = MediaConnectionCache(request, clock=clock)
        self._messenger = messenger

    @property
    def connections(self) -> MediaConnectionCache:
        """The connection cache, exposed so a caller can invalidate it."""
        return self._connections

    async def upload(
        self,
        plaintext: bytes,
        media_type: MediaType,
        mimetype: str,
        *,
        media_key: Optional[bytes] = None,
        media_key_timestamp: Optional[int] = None,
    ) -> MediaDescriptor:
        """Encrypt, upload and return the descriptor for one blob.

        On an upload failure the cached media connection is discarded and the
        upload is retried **once** against a fresh connection.  A stale ``auth``
        token is the common cause, and the reference's media retry behaves the
        same way.  A second failure propagates unchanged.
        """
        if not isinstance(mimetype, str) or not mimetype:
            raise ValueError("mimetype must be a non-empty str")
        encrypted = encrypt_media(plaintext, media_type, media_key=media_key)
        # The reference stamps every upload with the current Unix time,
        # and receivers use it to expire cached keys.
        # Left unset it is simply absent on the wire, which Messenger accepted
        # but did not render — so it is set here, once, for every media type.
        if media_key_timestamp is None:
            media_key_timestamp = int(time.time())

        async def attempt(force: bool) -> MediaDescriptor:
            connection = await self._connections.get(force=force)
            result = await upload_media(
                encrypted,
                self._http,
                host=connection.preferred_host(messenger=self._messenger),
                auth=connection.auth,
                media_type=media_type,
                messenger=self._messenger,
            )
            return descriptor_from_upload(
                encrypted,
                result,
                mimetype=mimetype,
                media_key_timestamp=media_key_timestamp,
            )

        try:
            return await attempt(force=False)
        except MediaUploadError:
            self._connections.invalidate()
            return await attempt(force=True)

    async def download(
        self,
        descriptor: MediaDescriptor,
        media_type: MediaType,
        *,
        force_connection: bool = False,
    ) -> bytes:
        """Fetch and verify one blob, using the cached host list."""
        connection = await self._connections.get(force=force_connection)
        return await _download_media(
            descriptor,
            self._http,
            hosts=connection.hostnames,
            media_type=media_type,
            messenger=self._messenger,
        )

    async def close(self) -> None:
        """Close the HTTP transport when this object created it."""
        if self._owns_http:
            close = getattr(self._http, "close", None)
            if close is not None:
                await close()

    async def __aenter__(self) -> "MediaService":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.close()
