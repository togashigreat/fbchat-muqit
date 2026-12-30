"""Messenger E2EE Noise XX WebSocket adapter."""
from __future__ import annotations

import asyncio
import inspect
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol
from urllib.parse import urlparse

from google.protobuf.message import DecodeError

from ..armadillo.proto.waWa6 import WAWebProtobufsWa6_pb2 as wa6
from ..client_payload import ClientPayload
from ..identity.cat import OpaqueCAT
from ..store.keystore import DeviceLoader
from .cert import CertificateError
from .framing import FRAME_MAX_SIZE, TransportError, TransportState, encode_frame
from .noise import NoiseError, WA_CONN_HEADER
from .noise_xx import ClientFinish, ClientXX, ServerHello

DEFAULT_ENDPOINT = "wss://web-chat-e2ee.facebook.com/ws/chat"
DEFAULT_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
DEFAULT_COMPRESSION = "CompressionContextTakeover"


class WebSocket(Protocol):
    async def send(self, data: bytes) -> Any: ...
    async def recv(self) -> bytes | str | None: ...
    async def close(self) -> Any: ...


WebSocketFactory = Callable[..., Awaitable[WebSocket]]


class E2EETransportError(Exception): pass
class TransportConnectionError(E2EETransportError): pass
class TransportHandshakeError(E2EETransportError): pass
class TransportCertificateError(TransportHandshakeError): pass
class TransportFrameError(E2EETransportError): pass
class TransportAuthenticationError(E2EETransportError): pass
class TransportClosedError(E2EETransportError): pass


@dataclass(frozen=True)
class MessengerWebSocketConfig:
    endpoint: str = DEFAULT_ENDPOINT
    base_url: str | None = None
    user_agent: str = DEFAULT_USER_AGENT
    compression: str = DEFAULT_COMPRESSION
    timeout: float | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    http_client: Any = None
    proxy: Any = None
    receive_timeout: float | None = None

    @property
    def origin(self) -> str:
        parsed = urlparse(self.endpoint)
        return self.base_url or f"{parsed.scheme}://{parsed.netloc}"

    @property
    def headers(self) -> dict[str, str]:
        result = {"Origin": self.origin, "Cache-Control": "no-cache", "Pragma": "no-cache", "User-Agent": self.user_agent}
        result.update(self.extra_headers)
        return result


class LogicalFrameReassembler:
    """Reassemble three-byte length-prefixed frames across WS messages."""

    def __init__(self, *, max_frame_size: int = FRAME_MAX_SIZE) -> None:
        self.max_frame_size = max_frame_size
        self._buffer = bytearray()
        self._expected: int | None = None

    def feed(self, message: bytes | bytearray | memoryview) -> list[bytes]:
        if not isinstance(message, (bytes, bytearray, memoryview)):
            raise TransportFrameError("WebSocket message must be binary")
        self._buffer.extend(bytes(message))
        result: list[bytes] = []
        while True:
            if self._expected is None:
                if len(self._buffer) < 3:
                    break
                self._expected = int.from_bytes(self._buffer[:3], "big")
                del self._buffer[:3]
                if self._expected >= self.max_frame_size:
                    self.reset()
                    raise TransportFrameError("logical frame too large")
            if len(self._buffer) < self._expected:
                break
            result.append(bytes(self._buffer[:self._expected]))
            del self._buffer[:self._expected]
            self._expected = None
        return result

    def finish(self) -> None:
        if self._buffer or self._expected is not None:
            raise TransportFrameError("incomplete logical frame")

    def reset(self) -> None:
        self._buffer.clear()
        self._expected = None


def _call_factory(factory: WebSocketFactory, config: MessengerWebSocketConfig) -> Awaitable[WebSocket]:
    kwargs = {"headers": config.headers, "compression": config.compression}
    if config.http_client is not None:
        kwargs["http_client"] = config.http_client
    if config.proxy is not None:
        kwargs["proxy"] = config.proxy
    try:
        value = factory(config.endpoint, **kwargs)
    except TypeError:
        value = factory(config.endpoint, config.headers, config.compression)
    return value if inspect.isawaitable(value) else _completed(value)


async def _completed(value: WebSocket) -> WebSocket:
    return value


def _server_hello_bytes(hello: ServerHello) -> bytes:
    message = wa6.HandshakeMessage()
    message.serverHello.ephemeral = hello.ephemeral
    message.serverHello.static = hello.static
    message.serverHello.payload = hello.certificate
    return message.SerializeToString(deterministic=True)


def _decode_server_hello(raw: bytes) -> ServerHello:
    message = wa6.HandshakeMessage()
    try:
        consumed = message.ParseFromString(raw)
    except DecodeError as exc:
        raise TransportHandshakeError("malformed server hello") from exc
    if consumed != len(raw) or not message.HasField("serverHello"):
        raise TransportHandshakeError("missing server hello")
    hello = message.serverHello
    if not hello.HasField("ephemeral") or not hello.HasField("static") or not hello.HasField("payload"):
        raise TransportHandshakeError("incomplete server hello")
    return ServerHello(bytes(hello.ephemeral), bytes(hello.static), bytes(hello.payload))


def _client_finish_bytes(finish: ClientFinish) -> bytes:
    message = wa6.HandshakeMessage()
    message.clientFinish.static = finish.static
    message.clientFinish.payload = finish.payload
    return message.SerializeToString(deterministic=True)


def _remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    value = deadline - time.monotonic()
    if value <= 0:
        raise asyncio.TimeoutError
    return value


class NoiseWebSocketTransport(AsyncIterator[bytes]):
    """A connected client-oriented transport with caller-owned receive reads."""

    def __init__(self, websocket: WebSocket, state: TransportState, config: MessengerWebSocketConfig,
                 frames: LogicalFrameReassembler | None = None, pending: deque[bytes] | None = None) -> None:
        self.websocket = websocket
        self.state = state
        self.config = config
        self._frames = frames if frames is not None else LogicalFrameReassembler()
        self._pending = pending if pending is not None else deque()
        self._write_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._closed = False
        self._active_receivers: set[asyncio.Task[Any]] = set()
        self._active_senders: set[asyncio.Task[Any]] = set()

    @classmethod
    async def connect(cls, *, keystore: DeviceLoader, facebook_user_id: str | int, cat: OpaqueCAT,
                      browser_user_agent: str, websocket_factory: WebSocketFactory,
                      config: MessengerWebSocketConfig | None = None, now: int | None = None,
                      ephemeral_private_key: bytes | None = None,
                      verify_certificate: Callable[[bytes, bytes], None] | None = None) -> "NoiseWebSocketTransport":
        config = config or MessengerWebSocketConfig(user_agent=browser_user_agent)
        socket: WebSocket | None = None
        deadline = time.monotonic() + config.timeout if config.timeout is not None else None
        frames = LogicalFrameReassembler()
        pending: deque[bytes] = deque()
        try:
            socket = await _await_with_deadline(_call_factory(websocket_factory, config), deadline)
            device = await _await_with_deadline(keystore.load_device(), deadline)
            if device is None:
                raise TransportHandshakeError("no stored E2EE device")
            try:
                static_private, _ = device.require_noise()
            except Exception as exc:
                raise TransportHandshakeError("stored device has no complete Noise identity") from exc
            if ephemeral_private_key is None:
                ephemeral_private = secrets.token_bytes(32)
            else:
                ephemeral_private = ephemeral_private_key
            client = ClientXX(ephemeral_private, static_private)
            payload = ClientPayload(facebook_user_id=facebook_user_id, device=device.device_id,
                                    cat=cat.token.encode("utf-8"), browser_user_agent=browser_user_agent).to_bytes()
            hello = client.client_hello()
            await cls._send_raw(socket, WA_CONN_HEADER + encode_frame(_wrap_client_hello(hello)), deadline)
            message_frames = await cls._read_frame(socket, frames, pending, deadline)
            server_hello = _decode_server_hello(message_frames)
            if verify_certificate is None:
                finish = client.accept_server_hello_with_certificate(server_hello, payload,
                                                                      now=int(time.time()) if now is None else now)
            else:
                try:
                    finish = client.accept_server_hello(server_hello, verify_certificate, payload)
                except CertificateError:
                    raise
                except Exception as exc:
                    raise TransportCertificateError(str(exc)) from exc
            await cls._send_raw(socket, encode_frame(_client_finish_bytes(finish)), deadline)
            return cls(socket, TransportState.from_noise(client.noise, "client"), config, frames, pending)
        except asyncio.CancelledError:
            if socket is not None:
                await _safe_close(socket)
            raise
        except TransportCertificateError:
            if socket is not None: await _safe_close(socket)
            raise
        except CertificateError as exc:
            if socket is not None: await _safe_close(socket)
            raise TransportCertificateError(str(exc)) from exc
        except TransportHandshakeError:
            if socket is not None: await _safe_close(socket)
            raise
        except TransportFrameError as exc:
            if socket is not None: await _safe_close(socket)
            raise
        except (NoiseError, TransportError, ValueError, asyncio.TimeoutError) as exc:
            if socket is not None: await _safe_close(socket)
            if isinstance(exc, asyncio.TimeoutError):
                raise TransportHandshakeError("WebSocket handshake timed out") from exc
            raise TransportHandshakeError(str(exc)) from exc
        except Exception as exc:
            if socket is not None: await _safe_close(socket)
            raise TransportConnectionError("WebSocket connection failed") from exc

    @staticmethod
    async def _send_raw(socket: WebSocket, data: bytes, deadline: float | None) -> None:
        await _await_with_deadline(socket.send(data), deadline)

    @staticmethod
    async def _read_frame(socket: WebSocket, reassembler: LogicalFrameReassembler,
                          pending: deque[bytes], deadline: float | None) -> bytes:
        if pending:
            return pending.popleft()
        while True:
            message = await _await_with_deadline(socket.recv(), deadline)
            if message is None:
                reassembler.finish()
                raise TransportConnectionError("WebSocket closed during handshake")
            frames = reassembler.feed(message)
            if frames:
                pending.extend(frames[1:])
                return frames[0]

    async def send(self, plaintext: bytes) -> None:
        task = asyncio.current_task()
        if task is not None: self._active_senders.add(task)
        try:
            async with self._write_lock:
                if self._closed:
                    raise TransportClosedError("transport is closed")
                try:
                    await self._send_raw(self.websocket, self.state.send(plaintext),
                                         _deadline_from_timeout(self.config.timeout))
                except TransportClosedError:
                    raise
                except TransportError:
                    raise
                except asyncio.CancelledError:
                    await self.close()
                    raise
                except Exception as exc:
                    await self.close()
                    raise TransportConnectionError("WebSocket write failed") from exc
        finally:
            if task is not None: self._active_senders.discard(task)

    async def receive(self) -> bytes:
        task = asyncio.current_task()
        if task is not None: self._active_receivers.add(task)
        try:
            if self._closed:
                raise TransportClosedError("transport is closed")
            while True:
                if self._pending:
                    frame = self._pending.popleft()
                else:
                    message = await _await_with_deadline(self.websocket.recv(), _deadline_from_timeout(self.config.receive_timeout))
                    if message is None:
                        try:
                            self._frames.finish()
                        except TransportFrameError:
                            await self.close()
                            raise
                        await self.close()
                        raise TransportClosedError("WebSocket closed")
                    frames = self._frames.feed(message)
                    self._pending.extend(frames)
                    if not self._pending:
                        continue
                    frame = self._pending.popleft()
                if self._closed:
                    raise TransportClosedError("transport is closed")
                try:
                    return self.state.receive(encode_frame(frame))
                except TransportError as exc:
                    await self.close()
                    raise TransportAuthenticationError(str(exc)) from exc
        except (TransportAuthenticationError, TransportClosedError):
            raise
        except TransportFrameError:
            await self.close()
            raise
        except asyncio.CancelledError:
            await self.close()
            raise
        except asyncio.TimeoutError as exc:
            await self.close()
            raise TransportConnectionError("WebSocket read timed out") from exc
        except Exception as exc:
            await self.close()
            raise TransportConnectionError("WebSocket read failed") from exc
        finally:
            if task is not None: self._active_receivers.discard(task)

    def __aiter__(self) -> "NoiseWebSocketTransport":
        return self

    async def __anext__(self) -> bytes:
        try:
            return await self.receive()
        except TransportClosedError as exc:
            raise StopAsyncIteration from exc

    async def close(self) -> None:
        current = asyncio.current_task()
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            for task in (*self._active_receivers, *self._active_senders):
                if task is not current and not task.done():
                    task.cancel()
            await _safe_close(self.websocket)


async def _await_with_deadline(awaitable: Awaitable[Any], deadline: float | None) -> Any:
    if deadline is None:
        return await awaitable
    return await asyncio.wait_for(awaitable, _remaining(deadline))


def _deadline_from_timeout(timeout: float | None) -> float | None:
    return time.monotonic() + timeout if timeout is not None else None


def _wrap_client_hello(ephemeral: bytes) -> bytes:
    message = wa6.HandshakeMessage()
    message.clientHello.ephemeral = ephemeral
    return message.SerializeToString(deterministic=True)


async def _safe_close(socket: WebSocket) -> None:
    task = asyncio.create_task(_close_result(socket))
    try:
        await asyncio.shield(asyncio.wait_for(asyncio.shield(task), 1.0))
    except (Exception, asyncio.CancelledError):
        if not task.done():
            task.add_done_callback(lambda completed: completed.exception() if not completed.cancelled() else None)


async def _close_result(socket: WebSocket) -> None:
    result = socket.close()
    if inspect.isawaitable(result):
        await result


WebSocketTransport = NoiseWebSocketTransport
E2EEWebSocketTransport = NoiseWebSocketTransport
FrameReassembler = LogicalFrameReassembler

__all__ = ["DEFAULT_ENDPOINT", "DEFAULT_USER_AGENT", "DEFAULT_COMPRESSION", "E2EETransportError",
           "TransportConnectionError", "TransportHandshakeError", "TransportCertificateError",
           "TransportFrameError", "TransportAuthenticationError", "TransportClosedError",
           "MessengerWebSocketConfig", "LogicalFrameReassembler", "NoiseWebSocketTransport",
           "WebSocketTransport", "E2EEWebSocketTransport", "FrameReassembler", "WebSocket", "WebSocketFactory"]
