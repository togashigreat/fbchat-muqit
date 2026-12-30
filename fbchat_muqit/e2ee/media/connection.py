"""The ``w:m`` media-connection IQ and its cache.

The media hosts and the upload/download auth token are obtained over the E2EE
websocket, not over HTTP::

    <iq type="set" xmlns="w:m" to="s.whatsapp.net"><media_conn/></iq>

and answered with::

    <iq type="result">
      <media_conn auth="…" ttl="…" auth_ttl="…" max_buckets="…">
        <host hostname="…"/> …
      </media_conn>
    </iq>

The result is cached until ``ttl`` expires.  ``request`` is the existing
correlated-request seam (:meth:`fbchat_muqit.e2ee.connection.E2EEConnection.request`),
so this module adds no new transport plumbing.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Optional, Protocol, Sequence

from ..runtime import WHATSAPP_SERVER_JID
from ..transport.node import JID, Node
from .errors import MediaConnectionError

__all__ = [
    "MEDIA_CONN_NAMESPACE",
    "MediaHost",
    "MediaConnection",
    "build_media_conn_iq",
    "parse_media_conn",
    "MediaConnectionCache",
]

MEDIA_CONN_NAMESPACE = "w:m"


class RequestSeam(Protocol):
    """Send one node and return its correlated response."""

    async def __call__(self, node: Node, *, timeout: float | None = None) -> Node: ...


@dataclass(frozen=True, slots=True)
class MediaHost:
    """One media host Messenger offered."""

    hostname: str


@dataclass(frozen=True, slots=True)
class MediaConnection:
    """A parsed ``<media_conn/>`` response.

    ``fetched_at`` is a monotonic timestamp, not wall-clock, so an NTP step
    cannot make a cached entry look fresh forever.
    """

    auth: str
    ttl: int
    auth_ttl: int
    max_buckets: int
    hosts: tuple[MediaHost, ...]
    fetched_at: float

    @property
    def hostnames(self) -> tuple[str, ...]:
        return tuple(host.hostname for host in self.hosts)

    def expired(self, *, now: float | None = None) -> bool:
        """True when ``ttl`` seconds have passed since the fetch."""
        current = time.monotonic() if now is None else now
        return current >= self.fetched_at + self.ttl

    def preferred_host(self, *, messenger: bool = True) -> str:
        """The host to use for an upload.

        Messenger prefers the **last** host — the reference calls this a hack
        and notes the primary host "doesn't work, even though it has the
        ``<upload/>`` tag".  Every other product uses the first.
        """
        if not self.hosts:
            raise MediaConnectionError("media connection carries no hosts")
        return (self.hosts[-1] if messenger else self.hosts[0]).hostname


def build_media_conn_iq(*, server_jid: JID = WHATSAPP_SERVER_JID) -> Node:
    """Build the ``<media_conn/>`` IQ.

    No ``id`` is set: the coordinator assigns one before writing and uses it to
    correlate the response, exactly as it does for every other request.
    """
    if not isinstance(server_jid, JID):
        raise TypeError("server_jid must be a JID")
    return Node(
        "iq",
        {"xmlns": MEDIA_CONN_NAMESPACE, "type": "set", "to": server_jid},
        [Node("media_conn")],
    )


def _text_attr(node: Node, name: str) -> str:
    value = node.attributes.get(name)
    if not isinstance(value, str) or not value:
        raise MediaConnectionError(f"media_conn is missing {name}")
    return value


def _int_attr(node: Node, name: str) -> int:
    """Read an integer attribute given as an int or a decimal string.

    The codec hands attributes back as strings; tests and direct callers may
    pass ints.  Anything else is a malformed response, not a default.
    """
    value = node.attributes.get(name)
    if isinstance(value, bool):
        raise MediaConnectionError(f"media_conn {name} is not an integer")
    if isinstance(value, int):
        if value < 0:
            raise MediaConnectionError(f"media_conn {name} is negative")
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    raise MediaConnectionError(f"media_conn is missing a usable {name}")


def parse_media_conn(node: Node, *, now: float | None = None) -> MediaConnection:
    """Parse a correlated ``<iq>`` response into a :class:`MediaConnection`."""
    if not isinstance(node, Node):
        raise TypeError("node must be a Node")
    children = [c for c in (node.content if isinstance(node.content, list) else [])
                if isinstance(c, Node)]
    media_conn = next((c for c in children if c.tag == "media_conn"), None)
    if media_conn is None:
        raise MediaConnectionError("response carries no media_conn child")
    hosts = tuple(
        MediaHost(hostname=_text_attr(child, "hostname"))
        for child in media_conn.content
        if isinstance(child, Node) and child.tag == "host"
    ) if isinstance(media_conn.content, list) else ()
    if not hosts:
        raise MediaConnectionError("media_conn carries no hosts")
    return MediaConnection(
        auth=_text_attr(media_conn, "auth"),
        ttl=_int_attr(media_conn, "ttl"),
        auth_ttl=_int_attr(media_conn, "auth_ttl"),
        max_buckets=_int_attr(media_conn, "max_buckets"),
        hosts=hosts,
        fetched_at=time.monotonic() if now is None else now,
    )


class MediaConnectionCache:
    """Fetch and cache one ``<media_conn/>`` result.

    One instance per connection.  ``force=True`` refreshes even when the cached
    entry is still valid, which is what a 403/404 on upload needs.
    """

    def __init__(self, request: RequestSeam, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._request = request
        self._clock = clock
        self._cached: Optional[MediaConnection] = None

    async def get(self, *, force: bool = False, timeout: float | None = 30.0) -> MediaConnection:
        """Return a usable media connection, fetching one when needed."""
        now = self._clock()
        if not force and self._cached is not None and not self._cached.expired(now=now):
            return self._cached
        response = await self._request(build_media_conn_iq(), timeout=timeout)
        parsed = parse_media_conn(response, now=now)
        self._cached = parsed
        return parsed

    @property
    def cached(self) -> Optional[MediaConnection]:
        """The last parsed connection, or ``None``.  Never fetches."""
        return self._cached

    def invalidate(self) -> None:
        self._cached = None
