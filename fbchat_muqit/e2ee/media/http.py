"""The default :class:`~fbchat_muqit.e2ee.media.types.HttpTransport`.

Only the two operations the media layer uses are implemented, with the whole
response body read into memory.  That bounds the supported file size — a
streaming implementation is a later optimisation, and the bound is stated rather
than discovered at runtime.

The session is created lazily so constructing this object never opens a
connection, and ``close()`` is idempotent so it can be called from a shutdown
path without ordering concerns.
"""
from __future__ import annotations

from typing import Mapping, Optional

import aiohttp

from .errors import MediaDownloadError, MediaUploadError
from .types import HttpResponse

__all__ = ["AiohttpTransport", "DEFAULT_HTTP_TIMEOUT"]

#: Seconds before a media request is abandoned.  Media hosts are slow relative
#: to the websocket but not unlimited; this is a local policy, not a protocol
#: constant.
DEFAULT_HTTP_TIMEOUT = 120.0


class AiohttpTransport:
    """``aiohttp``-backed transport for upload and download."""

    def __init__(
        self,
        session: Optional[aiohttp.ClientSession] = None,
        *,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        self._session = session
        self._owns_session = session is None
        self._timeout = timeout
        self._closed = False

    def _get_session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise RuntimeError("http transport is closed")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._timeout)
            )
        return self._session

    async def post(
        self,
        url: str,
        *,
        data: bytes,
        headers: Optional[Mapping[str, str]] = None,
    ) -> HttpResponse:
        try:
            async with self._get_session().post(url, data=data, headers=dict(headers or {})) as response:
                return HttpResponse(response.status, await response.read())
        except aiohttp.ClientError as exc:
            raise MediaUploadError(f"media upload request failed: {type(exc).__name__}") from exc

    async def get(
        self,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
    ) -> HttpResponse:
        try:
            async with self._get_session().get(url, headers=dict(headers or {})) as response:
                return HttpResponse(response.status, await response.read())
        except aiohttp.ClientError as exc:
            raise MediaDownloadError(
                f"media download request failed: {type(exc).__name__}"
            ) from exc

    async def close(self) -> None:
        """Close the session this object created.  Idempotent."""
        if self._closed:
            return
        self._closed = True
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    async def __aenter__(self) -> "AiohttpTransport":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.close()
