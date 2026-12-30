"""E2EE runtime lifecycle states, structured errors, IQ builders, and keepalive.

This module is transport-light: it defines the post-Noise lifecycle contract
used by :class:`~fbchat_muqit.e2ee.connection.E2EEConnection`.  It never opens a
socket and never reads from a websocket directly; all request/response
correlation is delegated to ``AsyncRequestCoordinator``.
"""
from __future__ import annotations

import asyncio
import math
import random
from dataclasses import dataclass
from enum import Enum
from typing import Awaitable, Callable, Protocol

from .coordinator import CoordinatorClosedError, EventStreamClosedError
from .lifecycle import FailureDiagnostic, NodeEventKind, ReferenceFailurePolicy
from .transport.node import JID, Node
from .transport.websocket import (
    TransportAuthenticationError,
    TransportCertificateError,
    TransportClosedError,
    TransportConnectionError,
    TransportFrameError,
    TransportHandshakeError,
)

WHATSAPP_SERVER_JID = JID("", "s.whatsapp.net")
ACTIVE_IQ_NAMESPACE = "passive"
KEEPALIVE_IQ_NAMESPACE = "w:p"


class ConnectionState(str, Enum):
    """Coarse E2EE runtime state.

    ``DISCONNECTED`` covers the window before ``E2EEConnection.connect()``
    establishes the Noise handshake.  A successful handshake moves to
    ``NOISE_CONNECTED``; only a server lifecycle ``success`` moves to
    ``AUTHENTICATED``; only a successful active IQ moves to ``ACTIVE``.
    """

    DISCONNECTED = "disconnected"
    NOISE_CONNECTED = "noise_connected"
    AUTHENTICATED = "authenticated"
    ACTIVE = "active"
    CLOSED = "closed"
    FAILED = "failed"


class RuntimeErrorCategory(str, Enum):
    NOISE_HANDSHAKE_FAILURE = "noise_handshake_failure"
    LIFECYCLE_FAILURE = "lifecycle_failure"
    LIFECYCLE_STREAM_ERROR = "lifecycle_stream_error"
    LIFECYCLE_TIMEOUT = "lifecycle_timeout"
    ACTIVE_IQ_FAILURE = "active_iq_failure"
    ACTIVE_IQ_TIMEOUT = "active_iq_timeout"
    KEEPALIVE_TIMEOUT = "keepalive_timeout"
    KEEPALIVE_REQUEST_FAILURE = "keepalive_request_failure"
    TRANSPORT_CLOSED = "transport_closed"
    MALFORMED_RESPONSE = "malformed_response"
    INVALID_STATE = "invalid_state"


class E2EERuntimeError(RuntimeError):
    """Base class for structured E2EE runtime failures."""

    category: RuntimeErrorCategory = RuntimeErrorCategory.INVALID_STATE


class InvalidConnectionState(E2EERuntimeError):
    category = RuntimeErrorCategory.INVALID_STATE


class LifecycleFailure(E2EERuntimeError):
    category = RuntimeErrorCategory.LIFECYCLE_FAILURE

    def __init__(self, diagnostic: FailureDiagnostic, policy: ReferenceFailurePolicy):
        super().__init__("lifecycle failure")
        self.diagnostic = diagnostic
        self.policy = policy

    @property
    def reason_category(self) -> str | None:
        return self.diagnostic.reason_category


class LifecycleStreamError(E2EERuntimeError):
    category = RuntimeErrorCategory.LIFECYCLE_STREAM_ERROR

    def __init__(self, kind: NodeEventKind):
        super().__init__("lifecycle stream error")
        self.kind = kind


class LifecycleTimeout(E2EERuntimeError):
    category = RuntimeErrorCategory.LIFECYCLE_TIMEOUT


class ActiveIQFailure(E2EERuntimeError):
    category = RuntimeErrorCategory.ACTIVE_IQ_FAILURE


class ActiveIQTimeout(E2EERuntimeError):
    category = RuntimeErrorCategory.ACTIVE_IQ_TIMEOUT


class KeepaliveTimeout(E2EERuntimeError):
    category = RuntimeErrorCategory.KEEPALIVE_TIMEOUT


class KeepaliveRequestFailure(E2EERuntimeError):
    category = RuntimeErrorCategory.KEEPALIVE_REQUEST_FAILURE


class TransportClosedFailure(E2EERuntimeError):
    category = RuntimeErrorCategory.TRANSPORT_CLOSED


class MalformedResponse(E2EERuntimeError):
    category = RuntimeErrorCategory.MALFORMED_RESPONSE


TRANSPORT_TERMINAL_ERRORS = (
    CoordinatorClosedError,
    EventStreamClosedError,
    TransportClosedError,
    TransportConnectionError,
    TransportFrameError,
    TransportAuthenticationError,
)


def build_active_iq(*, server_jid: JID = WHATSAPP_SERVER_JID) -> Node:
    """Build the post-lifecycle ``<active/>`` IQ (no request id)."""
    if not isinstance(server_jid, JID):
        raise TypeError("server_jid must be a JID")
    return Node(
        "iq",
        {
            "xmlns": ACTIVE_IQ_NAMESPACE,
            "type": "set",
            "to": server_jid,
        },
        [Node("active")],
    )


def build_keepalive_iq(*, server_jid: JID = WHATSAPP_SERVER_JID) -> Node:
    """Build the WhatsApp-style ``w:p`` keepalive IQ (no request id)."""
    if not isinstance(server_jid, JID):
        raise TypeError("server_jid must be a JID")
    return Node(
        "iq",
        {
            "xmlns": KEEPALIVE_IQ_NAMESPACE,
            "type": "get",
            "to": server_jid,
        },
        None,
    )


def validate_iq_response(node: Node) -> None:
    """Reject a correlated response that is not a successful IQ/ack."""
    if not isinstance(node, Node):
        raise MalformedResponse("response is not a Node")
    if node.tag not in {"iq", "ack"}:
        raise MalformedResponse("unexpected response tag")
    if not isinstance(node.attributes.get("id"), str):
        raise MalformedResponse("response is missing a request id")
    if node.tag == "iq" and node.attributes.get("type") == "error":
        raise MalformedResponse("iq error response")


def _transport_closed(error: BaseException) -> TransportClosedFailure:
    failure = TransportClosedFailure("transport closed")
    failure.__cause__ = error
    return failure


@dataclass(frozen=True)
class KeepaliveConfig:
    """Randomized keepalive interval and per-request response deadline."""

    min_interval: float = 20.0
    max_interval: float = 30.0
    response_timeout: float = 10.0

    def __post_init__(self) -> None:
        values = (self.min_interval, self.max_interval, self.response_timeout)
        if any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in values):
            raise ValueError("keepalive timing values must be numbers")
        if not all(math.isfinite(float(value)) for value in values):
            raise ValueError("keepalive timing values must be finite")
        if not (0 < self.min_interval <= self.max_interval):
            raise ValueError("keepalive interval range is invalid")
        if not self.response_timeout > 0:
            raise ValueError("keepalive response timeout must be positive")

    def next_interval(self, rng: random.Random | None = None) -> float:
        if self.min_interval == self.max_interval:
            return self.min_interval
        source = rng if rng is not None else random
        return source.uniform(self.min_interval, self.max_interval)


class RequestSeam(Protocol):
    async def __call__(self, node: Node, *, timeout: float | None = None) -> Node: ...


class KeepaliveSupervisor:
    """One keepalive task per connection; never reads the websocket itself."""

    def __init__(
        self,
        request: RequestSeam,
        is_active: Callable[[], bool],
        on_failure: Callable[[E2EERuntimeError], Awaitable[None]],
        *,
        config: KeepaliveConfig,
        rng: random.Random | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._request = request
        self._is_active = is_active
        self._on_failure = on_failure
        self._config = config
        self._rng = rng
        self._sleep = sleep

    async def run(self) -> None:
        while self._is_active():
            await self._sleep(self._config.next_interval(self._rng))
            if not self._is_active():
                return
            try:
                response = await self._request(build_keepalive_iq(), timeout=self._config.response_timeout)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError as exc:
                failure = KeepaliveTimeout("keepalive response timed out")
                failure.__cause__ = exc
                await self._on_failure(failure)
                return
            except TRANSPORT_TERMINAL_ERRORS as exc:
                await self._on_failure(_transport_closed(exc))
                return
            except Exception as exc:
                failure = KeepaliveRequestFailure("keepalive request failed")
                failure.__cause__ = exc
                await self._on_failure(failure)
                return
            try:
                validate_iq_response(response)
            except MalformedResponse as exc:
                await self._on_failure(exc)
                return


__all__ = [
    "ACTIVE_IQ_NAMESPACE",
    "ConnectionState",
    "E2EERuntimeError",
    "InvalidConnectionState",
    "KeepaliveConfig",
    "KeepaliveRequestFailure",
    "KeepaliveSupervisor",
    "KeepaliveTimeout",
    "KEEPALIVE_IQ_NAMESPACE",
    "LifecycleFailure",
    "LifecycleStreamError",
    "LifecycleTimeout",
    "ActiveIQFailure",
    "ActiveIQTimeout",
    "MalformedResponse",
    "RuntimeErrorCategory",
    "TransportClosedFailure",
    "WHATSAPP_SERVER_JID",
    "build_active_iq",
    "build_keepalive_iq",
    "validate_iq_response",
]