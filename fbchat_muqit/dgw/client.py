"""DGW stream-group client: websocket transport, stream lifecycle, acks.

This implements the parts of the gateway request-stream protocol needed to
open a stream (``EstablishStream``), send a request body, send amendments and
receive responses. It is transport-only: the presence semantics live in
:mod:`fbchat_muqit.dgw.presence`.

Lifecycle (recovered from the browser client):

1. Connect the grouped websocket to ``<endpoint>/<service>`` with the DGW query
   parameters and the group app header.
2. Allocate a stream id and send ``EstablishStream`` whose body is the UTF-8
   JSON map of ``x-dgw-app-``-prefixed request headers.
3. Wait for the matching ``EstablishStream`` response with ``{"code": 200}``.
4. Send ``Data`` containing a Compact-Thrift ``Payload.request_body``.
5. Read ``Data`` responses containing ``Payload.response`` deltas; acknowledge
   transport data when asked and send ``Payload.ack`` when ``ack_level == 20``.
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional
from urllib.parse import quote

from ..logging.logger import get_logger
from . import framing, thrift

logger = get_logger()


def _consume_task_exception(task: asyncio.Task) -> None:
    """Retrieve an abandoned task's exception to avoid loop warnings."""
    if not task.cancelled():
        task.exception()

#: ``AckLevel.Device``: the server wants an application-level ack.
ACK_LEVEL_DEVICE = 20
#: ``Ack.Success``.
ACK_SUCCESS = 200


class DGWError(Exception):
    pass


class DGWNotSentError(DGWError):
    """The frame was never handed to the transport.

    A caller may safely retry an operation that failed with this error: no
    request body reached the server, so a retry cannot duplicate an effect.
    """


class DGWEstablishError(DGWNotSentError):
    """The stream could not be established; no request body was sent."""


@dataclass
class DGWConfig:
    """Connection parameters for the gateway websocket."""

    fb_id: str
    device_id: str
    user_agent: str
    cookie_header: str
    endpoint: str = "wss://gateway.facebook.com/ws"
    app_id: str = "2220391788200892"
    app_version: str = "0"
    auth_type: str = "1:0"
    dgw_version: int = 5
    tier: str = "prod"
    service: str = "realtime"
    region_hint: Optional[str] = None
    logging_id: Optional[str] = None
    referer: str = "https://www.facebook.com/"
    group_headers: Dict[str, str] = field(default_factory=lambda: {"stream-group": "group1"})
    connect_timeout: float = 30.0
    establish_timeout: float = 30.0
    ping_interval: float = 20.0


def build_connect_url(config: DGWConfig) -> str:
    """Build the grouped websocket URL (query params + ``/<service>``)."""
    params: Dict[str, str] = {
        "x-dgw-appid": str(config.app_id),
        "x-dgw-appversion": str(config.app_version),
        "x-dgw-authtype": config.auth_type,
        "x-dgw-version": str(config.dgw_version),
        "x-dgw-uuid": config.fb_id,
        "x-dgw-tier": config.tier,
        "x-dgw-deviceid": config.device_id,
    }
    if config.region_hint:
        params["x-dgw-regionhint"] = config.region_hint
    if config.logging_id:
        params["x-dgw-loggingid"] = config.logging_id
    for key, value in config.group_headers.items():
        params[f"x-dgw-app-{key}"] = value
    query = "&".join(
        f"{quote(k, safe='')}={quote(str(v), safe=':')}" for k, v in params.items()
    )
    return f"{config.endpoint.rstrip('/')}/{config.service}?{query}"


def convert_headers(
    headers: Dict[str, Any],
    *,
    has_body: bool,
    referer: str,
) -> Dict[str, str]:
    """Port of ``DGWRequestStreamUtils.convertHeaders``."""
    out: Dict[str, str] = {}
    for key, value in headers.items():
        if isinstance(value, str):
            out[f"XRSS-{key}"] = value
        elif isinstance(value, bool):
            out[f"XRSB-{key}"] = "true" if value else "false"
        elif isinstance(value, (int, float)):
            out[f"XRSN-{key}"] = str(value)
        elif value is not None:
            out[f"XRSO-{key}"] = base64.b64encode(
                json.dumps(value).encode("utf-8")
            ).decode("ascii")
    if has_body:
        out["xrs-body"] = "true"
    out["XRS-Accept-Ack"] = "RSAck"
    out.setdefault("XRSS-http_referer", referer)
    return out


class DGWStream:
    """One request stream multiplexed over a :class:`DGWClient` socket."""

    def __init__(
        self, client: "DGWClient", stream_id: int, *, raw: bool = False
    ) -> None:
        self._client = client
        self.stream_id = stream_id
        self.flow_status: Optional[int] = None
        self._closed = False
        self._terminated = False
        #: Raw streams carry UTF-8 payloads (the Lightspeed JSON protocol)
        #: instead of Compact-Thrift ``Payload`` frames.
        self.raw = raw

        self.on_data: Optional[Callable[[str], None]] = None
        self.on_flow_status: Optional[Callable[[int], None]] = None
        self.on_log: Optional[Callable[[str], None]] = None
        self.on_termination: Optional[Callable[[str], None]] = None
        self._amend_futures: Dict[int, asyncio.Future] = {}

    # -- outgoing -------------------------------------------------------
    async def send(self, payload: bytes, *, request_ack: bool = False) -> None:
        if self._closed:
            raise DGWNotSentError("stream is closed")
        await self._client.send_frame(
            framing.encode_data(self.stream_id, payload, request_ack=request_ack)
        )

    async def amend(self, amendment: bytes, *, with_ack: bool = False) -> Optional[asyncio.Future]:
        """Send a ``Payload.amend``; return a future for the app-level ack."""
        amendment_id = self._client.next_amendment_id() if with_ack else None
        payload = thrift.encode_amend(amendment, amendment_id=amendment_id)
        future = None
        if amendment_id is not None:
            future = asyncio.get_running_loop().create_future()
            self._amend_futures[amendment_id] = future
        try:
            await self.send(payload)
        except BaseException:
            # Never leave a future behind when the frame was not sent.
            if amendment_id is not None and future is not None:
                self._amend_futures.pop(amendment_id, None)
                if not future.done():
                    future.cancel()
            raise
        return future

    async def cancel(self) -> None:
        """Best-effort end-of-data and local retirement.

        Cancelling a stream is cleanup, so a dead socket must not turn it into
        an exception.  The stream is always removed from its client and any
        outstanding amendment futures are failed.
        """
        if not self._closed:
            try:
                await self._client.send_frame(
                    framing.encode_end_of_data(self.stream_id)
                )
            except Exception as exc:  # noqa: BLE001 - cleanup is best effort
                logger.debug(
                    "DGW stream %s cancel could not send end-of-data: %s",
                    self.stream_id,
                    exc,
                )
        self._fail("stream closed", notify=False)
        self._client._discard_stream(self.stream_id)

    # -- incoming (called by the client) --------------------------------
    async def _handle_data(self, payload: bytes) -> None:
        if self.raw:
            # Lightspeed streams carry one JSON document per Data frame.
            if self.on_data is not None:
                self.on_data(payload.decode("utf-8", "replace"))
            return
        decoded = thrift.decode_payload(payload)
        if decoded.response is not None:
            await self._handle_response(decoded.response)
        elif decoded.pong_ping_id is not None:
            logger.debug("DGW pong for stream %s", self.stream_id)

    async def _handle_response(self, response: thrift.StreamResponse) -> None:
        for delta in response.deltas:
            if delta.flow_status is not None:
                if delta.flow_status != self.flow_status:
                    self.flow_status = delta.flow_status
                    if self.on_flow_status is not None:
                        self.on_flow_status(delta.flow_status)
            elif delta.data is not None:
                if self.on_data is not None:
                    self.on_data(delta.data.decode("utf-8", "replace"))
            elif delta.amend_id is not None:
                future = self._amend_futures.pop(delta.amend_id, None)
                if future is not None and not future.done():
                    future.set_result(bool(delta.amend_accepted))
            elif delta.termination_reason is not None:
                message = delta.termination_message or "stream terminated"
                self._client._retire_stream(self.stream_id, message)
            elif delta.log_message is not None and self.on_log is not None:
                self.on_log(delta.log_message)

        if (
            response.ack_level == ACK_LEVEL_DEVICE
            and response.response_id is not None
            and not self._closed
        ):
            await self.send(thrift.encode_response_ack(response.response_id, ACK_SUCCESS))

    # -- retirement -----------------------------------------------------
    def _fail(self, reason: str, *, notify: bool = True) -> None:
        """Mark the stream dead, fail amendment futures and notify once."""
        self._closed = True
        self._fail_amend_futures(DGWError(reason))
        if notify and not self._terminated:
            self._terminated = True
            callback = self.on_termination
            if callback is not None:
                try:
                    callback(reason)
                except Exception as exc:  # noqa: BLE001 - never kill the reader
                    logger.warning(
                        "DGW stream %s termination callback failed: %s",
                        self.stream_id,
                        exc,
                    )

    def _fail_amend_futures(self, exc: BaseException) -> None:
        futures = list(self._amend_futures.values())
        self._amend_futures.clear()
        for future in futures:
            if not future.done():
                future.set_exception(exc)

    def cancel_amendment(self, future: asyncio.Future) -> None:
        """Forget a caller-abandoned amendment future."""
        for amendment_id, candidate in list(self._amend_futures.items()):
            if candidate is future:
                self._amend_futures.pop(amendment_id, None)
                break
        if not future.done():
            future.cancel()


class DGWClient:
    """A single grouped websocket carrying one or more request streams."""

    def __init__(self, session, config: DGWConfig) -> None:
        self._session = session
        self._config = config
        self._ws = None
        self._reader_task: Optional[asyncio.Task] = None
        self._ping_task: Optional[asyncio.Task] = None
        self._decoder = framing.FrameDecoder()
        self._streams: Dict[int, DGWStream] = {}
        self._establish_waiters: Dict[int, asyncio.Future] = {}
        self._next_stream_id = 1
        self._next_amendment_id = 1
        self._closed = False
        self._ws_close_task: Optional[asyncio.Task] = None

    # -- lifecycle ------------------------------------------------------
    async def connect(self) -> None:
        url = build_connect_url(self._config)
        headers = {
            "Cookie": self._config.cookie_header,
            "User-Agent": self._config.user_agent,
            "Origin": "https://www.facebook.com",
            "Referer": self._config.referer,
            "Host": "gateway.facebook.com",
        }
        self._closed = False
        self._ws_close_task = None
        try:
            self._ws = await asyncio.wait_for(
                self._session.ws_connect(
                    url, headers=headers, heartbeat=self._config.ping_interval, autoping=True
                ),
                timeout=self._config.connect_timeout,
            )
            self._reader_task = asyncio.create_task(self._reader_loop())
            self._ping_task = asyncio.create_task(self._ping_loop())
        except BaseException:
            # A failed or cancelled startup must not leave a socket or task
            # behind for a later connect() to trip over.
            self._closed = True
            ws = self._ws
            self._ws = None
            for task in (self._ping_task, self._reader_task):
                if task is not None and not task.done():
                    task.cancel()
            self._ping_task = None
            self._reader_task = None
            if ws is not None and not getattr(ws, "closed", True):
                try:
                    await ws.close()
                except BaseException:  # noqa: BLE001 - preserve the original error
                    pass
            raise
        logger.debug("DGW connected to %s", self._config.service)

    async def close(self) -> None:
        """Stop the transport and settle everything that was waiting on it."""
        self._closed = True
        current = asyncio.current_task()
        for task in (self._ping_task, self._reader_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:  # noqa: BLE001 - close is cleanup
                    logger.debug("DGW task stopped with an error: %s", exc)
        self._ping_task = None
        self._reader_task = None

        self._settle_establish_waiters("connection closed")
        for stream_id in list(self._streams):
            self._retire_stream(stream_id, "connection closed")

        close_task = self._ws_close_task
        self._ws_close_task = None
        if close_task is not None:
            if not close_task.done():
                try:
                    await close_task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:  # noqa: BLE001
                    logger.debug("DGW websocket close failed: %s", exc)
        ws = self._ws
        self._ws = None
        if ws is not None and not getattr(ws, "closed", True):
            try:
                await ws.close()
            except Exception as exc:  # noqa: BLE001 - close is cleanup
                logger.debug("DGW websocket close failed: %s", exc)

    # -- stream creation ------------------------------------------------
    async def open_stream(
        self,
        method: str,
        body: Optional[bytes] = None,
        *,
        referer: Optional[str] = None,
        on_data: Optional[Callable[[str], None]] = None,
        on_flow_status: Optional[Callable[[int], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_termination: Optional[Callable[[str], None]] = None,
    ) -> DGWStream:
        """Establish a stream for ``method`` and send ``body`` if given.

        Callbacks are installed before the request body is sent so a fast
        ``Started`` delta cannot be missed.
        """
        if self._ws is None or self._closed:
            raise DGWNotSentError("not connected")
        stream_id = self._allocate_stream_id()
        stream = DGWStream(self, stream_id)
        stream.on_data = on_data
        stream.on_flow_status = on_flow_status
        stream.on_log = on_log
        stream.on_termination = on_termination
        self._streams[stream_id] = stream

        headers = convert_headers(
            {"method": method},
            has_body=body is not None,
            referer=referer or self._config.referer,
        )
        prefixed = {f"x-dgw-app-{key}": value for key, value in headers.items()}
        header_bytes = json.dumps(prefixed).encode("utf-8")

        waiter = asyncio.get_running_loop().create_future()
        self._establish_waiters[stream_id] = waiter
        try:
            await self.send_frame(framing.encode_establish_stream(stream_id, header_bytes))
            try:
                await asyncio.wait_for(waiter, timeout=self._config.establish_timeout)
            except asyncio.TimeoutError:
                raise DGWEstablishError(
                    f"stream {stream_id} establishment timed out"
                )
            if body is not None:
                await stream.send(thrift.encode_request_body(body))
        except BaseException:
            # Timeout, cancellation, a dead socket or a rejected establish all
            # leave no usable stream; drop the entry and any waiter.
            self._abandon_stream(stream_id)
            raise
        return stream

    async def open_raw_stream(
        self,
        body: Optional[bytes] = None,
        *,
        headers: Optional[Dict[str, Any]] = None,
        parameters: Optional[bytes] = None,
        ack_required: bool = True,
        referer: Optional[str] = None,
        on_data: Optional[Callable[[str], None]] = None,
        on_flow_status: Optional[Callable[[int], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_termination: Optional[Callable[[str], None]] = None,
    ) -> DGWStream:
        """Establish a raw (Lightspeed JSON) stream and send ``body``.

        Lightspeed streams differ from request streams: the first Data frame is
        the UTF-8 JSON document itself (not a Compact-Thrift request body), and
        the server answers with plain JSON on the same stream.  ``ack_required``
        mirrors the reference's ``establishStream(..., true)``: the first frame
        asks the server for a transport ack.
        """
        if self._ws is None or self._closed:
            raise DGWNotSentError("not connected")
        stream_id = self._allocate_stream_id()
        stream = DGWStream(self, stream_id, raw=True)
        stream.on_data = on_data
        stream.on_flow_status = on_flow_status
        stream.on_log = on_log
        stream.on_termination = on_termination
        self._streams[stream_id] = stream

        converted = convert_headers(
            headers or {},
            has_body=body is not None,
            referer=referer or self._config.referer,
        )
        if parameters is None:
            prefixed = {f"x-dgw-app-{key}": value for key, value in converted.items()}
            header_bytes = json.dumps(prefixed).encode("utf-8")
        else:
            header_bytes = parameters

        waiter = asyncio.get_running_loop().create_future()
        self._establish_waiters[stream_id] = waiter
        try:
            await self.send_frame(framing.encode_establish_stream(stream_id, header_bytes))
            try:
                await asyncio.wait_for(waiter, timeout=self._config.establish_timeout)
            except asyncio.TimeoutError:
                raise DGWEstablishError(
                    f"stream {stream_id} establishment timed out"
                )
            if body is not None:
                await stream.send(body, request_ack=ack_required)
        except BaseException:
            self._abandon_stream(stream_id)
            raise
        return stream

    def _allocate_stream_id(self) -> int:
        stream_id = self._next_stream_id
        self._next_stream_id += 1
        return stream_id

    def next_amendment_id(self) -> int:
        value = self._next_amendment_id
        self._next_amendment_id += 1
        return value

    # -- retirement -----------------------------------------------------
    def _settle_establish_waiters(self, reason: str) -> None:
        waiters = list(self._establish_waiters.values())
        self._establish_waiters.clear()
        for waiter in waiters:
            if not waiter.done():
                waiter.set_exception(DGWEstablishError(reason))

    def _retire_stream(
        self, stream_id: int, reason: str, *, notify: bool = True
    ) -> None:
        """Drop one stream and fail everything waiting on it."""
        stream = self._streams.pop(stream_id, None)
        waiter = self._establish_waiters.pop(stream_id, None)
        if waiter is not None and not waiter.done():
            waiter.set_exception(DGWEstablishError(reason))
        if stream is not None:
            stream._fail(reason, notify=notify)

    def _discard_stream(self, stream_id: int) -> None:
        """Forget a stream that the caller closed itself."""
        self._streams.pop(stream_id, None)
        waiter = self._establish_waiters.pop(stream_id, None)
        if waiter is not None and not waiter.done():
            waiter.cancel()

    def _abandon_stream(self, stream_id: int) -> None:
        """Clean up a stream whose establishment failed or was cancelled."""
        stream = self._streams.pop(stream_id, None)
        waiter = self._establish_waiters.pop(stream_id, None)
        if waiter is not None and not waiter.done():
            waiter.cancel()
        if stream is not None:
            stream._fail("stream abandoned", notify=False)

    def _mark_dead(self, reason: str) -> None:
        """Single failure path for the reader and the ping loop.

        Both loops report here so a dead socket produces the same outcome:
        no lingering streams, no waiters stuck until their timeout, and no
        orphaned task left sending pings.
        """
        if self._closed and not self._streams and not self._establish_waiters:
            return
        self._closed = True
        self._settle_establish_waiters(reason)
        for stream_id in list(self._streams):
            self._retire_stream(stream_id, reason)
        current = asyncio.current_task()
        for task in (self._reader_task, self._ping_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
        self._schedule_ws_close()

    def _schedule_ws_close(self) -> None:
        if self._ws_close_task is not None and not self._ws_close_task.done():
            return
        ws = self._ws
        if ws is None or getattr(ws, "closed", True):
            return
        try:
            self._ws_close_task = asyncio.create_task(ws.close())
            self._ws_close_task.add_done_callback(_consume_task_exception)
        except Exception:  # noqa: BLE001 - a test double may not be closeable
            self._ws_close_task = None

    # -- sending --------------------------------------------------------
    async def send_frame(self, frame: bytes) -> None:
        if self._ws is None or self._closed or getattr(self._ws, "closed", False):
            raise DGWNotSentError("websocket is not open")
        await self._ws.send_bytes(frame)

    # -- receiving ------------------------------------------------------
    async def _reader_loop(self) -> None:
        reason = "connection closed"
        try:
            async for message in self._ws:
                if message.type.name == "BINARY":
                    for frame in self._decoder.feed(bytes(message.data)):
                        await self._dispatch(frame)
                elif message.type.name in ("CLOSE", "CLOSED", "CLOSING", "ERROR"):
                    reason = "websocket closed"
                    break
                if self._closed:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            reason = f"reader failed: {exc}"
            logger.warning("DGW reader stopped: %s", exc)
        finally:
            self._mark_dead(reason)

    async def _ping_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(self._config.ping_interval)
                if self._closed:
                    break
                ws = self._ws
                if ws is None or getattr(ws, "closed", False):
                    raise DGWError("websocket is not open")
                await ws.send_bytes(framing.encode_ping())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # A failed ping is a transport failure just like a failed read.
            logger.warning("DGW ping stopped: %s", exc)
            self._mark_dead(f"ping failed: {exc}")

    async def _dispatch(self, frame: framing.DGWFrame) -> None:
        if self._closed:
            return
        ftype = frame.frame_type
        if ftype == framing.FRAME_ESTABLISH_STREAM:
            await self._handle_establish(frame)
        elif ftype == framing.FRAME_DATA:
            if frame.ack_requested and frame.stream_id is not None:
                await self.send_frame(framing.encode_ack(frame.stream_id, frame.ack_id or 0))
            stream = self._streams.get(frame.stream_id or -1)
            if stream is not None:
                await stream._handle_data(frame.payload)
        elif ftype == framing.FRAME_ACK:
            logger.debug("DGW ack stream=%s id=%s", frame.stream_id, frame.ack_id)
        elif ftype == framing.FRAME_PING:
            await self.send_frame(framing.encode_pong())
        elif ftype == framing.FRAME_PONG:
            pass
        elif ftype == framing.FRAME_END_OF_DATA:
            self._retire_stream(frame.stream_id or -1, "end of data")
        elif ftype == framing.FRAME_DEAUTH:
            logger.warning("DGW deauth received")
            self._mark_dead("deauth received")
        elif ftype == framing.FRAME_DRAIN:
            logger.warning("DGW drain received: %r", frame.payload)

    async def _handle_establish(self, frame: framing.DGWFrame) -> None:
        stream_id = frame.stream_id or -1
        waiter = self._establish_waiters.pop(stream_id, None)
        if waiter is None or waiter.done():
            return
        try:
            params = json.loads(frame.payload.decode("utf-8")) if frame.payload else {}
        except (ValueError, UnicodeDecodeError):
            params = {}
        code = params.get("code")
        try:
            accepted = code is None or int(code) == 200
        except (TypeError, ValueError):
            accepted = False
        if accepted:
            waiter.set_result(True)
        else:
            reason = f"establish failed: {params}"
            self._retire_stream(stream_id, reason, notify=False)
            waiter.set_exception(DGWEstablishError(reason))
