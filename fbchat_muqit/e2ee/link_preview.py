"""Resolve minimal preview metadata for an encrypted URL share.

The native client sends Facebook link shares as an Armadillo XMA
``MSG_RECEIVER_FETCH`` carrying the URL, title/subtitle and a ``contentRef``
identifier.  The recipient then fetches the rich ``xma_dataclass`` lazily and
caches it.  We use the same minimal envelope: one authenticated HTML GET, no
preview-image download or media upload.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import parse_qs, urlparse

__all__ = [
    "LinkPreview",
    "LinkPreviewError",
    "is_facebook_url",
    "resolve_link_preview",
]

_FACEBOOK_HOSTS = (
    "facebook.com",
    "fb.com",
    "fb.watch",
    "m.me",
    "messenger.com",
)
_MAX_HTML_BYTES = 262_144
_URL_ID_KEYS = ("story_fbid", "post_id", "content_id", "fbid", "multi_permalinks")
_URL_PATH_PATTERNS = (
    re.compile(r"/(?:posts|reel|videos|permalink)/(\d+)"),
)
_BODY_ID_PATTERNS = tuple(
    re.compile(r'"' + re.escape(key) + r'"\s*:\s*"?(\d+)')
    for key in _URL_ID_KEYS
)


class LinkPreviewError(RuntimeError):
    """The URL could not be fetched or decoded into preview metadata."""


@dataclass(frozen=True)
class LinkPreview:
    url: str
    final_url: str
    title: Optional[str] = None
    description: Optional[str] = None
    identifier: Optional[str] = None
    is_facebook: bool = False


class _PageMetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self._in_title = False
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs) -> None:
        attrs = {name.lower(): (value or "") for name, value in attrs}
        if tag.lower() == "title":
            self._in_title = True
        elif tag.lower() == "meta":
            key = attrs.get("property") or attrs.get("name")
            content = attrs.get("content")
            if key and content is not None:
                self.meta[key.strip().lower()] = html.unescape(content).strip()

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)


def is_facebook_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == suffix or host.endswith("." + suffix) for suffix in _FACEBOOK_HOSTS)


def _clean(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    cleaned = " ".join(html.unescape(value).split())
    return cleaned or None


def _extract_identifier(final_url: str, body: str) -> Optional[str]:
    parsed = urlparse(final_url)
    query = parse_qs(parsed.query)
    for key in _URL_ID_KEYS:
        for value in query.get(key, ()):
            if value.isdigit():
                return value
    for pattern in _URL_PATH_PATTERNS:
        match = pattern.search(parsed.path)
        if match:
            return match.group(1)
    for pattern in _BODY_ID_PATTERNS:
        match = pattern.search(body)
        if match:
            return match.group(1)
    return None


def _split_title(
    title: Optional[str], description: Optional[str], doc_title: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    if description or not doc_title:
        return title, description
    if title and doc_title.startswith(title + " - "):
        remainder = _clean(doc_title[len(title) + 3 :])
        if remainder:
            return title, remainder
    if title == doc_title and " - " in doc_title:
        head, remainder = doc_title.split(" - ", 1)
        head, remainder = _clean(head), _clean(remainder)
        if head and remainder:
            return head, remainder
    return title, description


async def resolve_link_preview(
    http_session,
    url: str,
    *,
    timeout: float = 20,
    max_bytes: int = _MAX_HTML_BYTES,
) -> LinkPreview:
    """Fetch ``url`` once and extract the small metadata an XMA card needs."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("url must be a non-empty str")
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("url must be an absolute http(s) URL")
    if http_session is None:
        raise LinkPreviewError("HTTP session is not available")

    try:
        async with http_session.get(
            url,
            allow_redirects=True,
            timeout=timeout,
        ) as response:
            final_url = str(getattr(response, "url", url))
            status = getattr(response, "status", 200)
            body = await response.content.read(max_bytes)
    except Exception as exc:  # aiohttp errors, timeouts, DNS/TLS failures
        raise LinkPreviewError(str(exc)) from exc

    if not 200 <= int(status) < 300:
        raise LinkPreviewError(f"URL returned HTTP {status}")

    if isinstance(body, bytes):
        text = body.decode("utf-8", "replace")
    else:
        text = str(body)

    parser = _PageMetadataParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        pass
    doc_title = _clean(" ".join(parser.title_parts))
    title = _clean(parser.meta.get("og:title")) or doc_title
    description = _clean(
        parser.meta.get("og:description") or parser.meta.get("description")
    )
    title, description = _split_title(title, description, doc_title)
    return LinkPreview(
        url=url,
        final_url=final_url,
        title=title,
        description=description,
        identifier=_extract_identifier(final_url, text),
        is_facebook=is_facebook_url(url) or is_facebook_url(final_url),
    )
