"""Facebook gateway (DGW) realtime connection.

The original implementation opened ``wss://gateway.facebook.com/ws/realtime``
and sent hand-rolled subscription frames with the wrong framing, so the server
never established a stream (it only answered with a Pong). This rewrite uses
the recovered DGW stream-group protocol and hosts the ``PresenceUnifiedJSON``
request stream, which is the modern presence channel.

See :mod:`fbchat_muqit.dgw.client` for the transport and
:mod:`fbchat_muqit.dgw.presence` for the presence semantics.

Lifecycle
---------

``connect`` either returns a live connection or raises; it never returns a
half-open instance.  The owner can then await :meth:`FacebookRealtime.wait_closed`
to learn that the presence stream ended or the DGW socket failed, stop the
instance, and open a fresh one.  ``stop`` is idempotent and completes the
closure signal itself.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any, Callable, Dict, List, Optional

from .dgw import (
    Availability,
    DGWClient,
    DGWConfig,
    DGWError,
    FlowStatus,
    PresenceUnifiedClient,
    PresenceUpdate,
)
from .logging.logger import get_logger
from .state import State

logger = get_logger()

#: Callback receiving a contact-presence snapshot keyed by user id.
#:
#: The callback may be synchronous or return an awaitable.  The client passes
#: its synchronous ``_publish_presence`` bridge here.
PresenceCallback = Callable[[Dict[str, PresenceUpdate]], Any]


def get_cookie_header(session, url: str) -> str:
    """Extract cookies for ``url`` from an aiohttp session."""
    from yarl import URL

    return session.cookie_jar.filter_cookies(URL(url)).output(header="", sep=";").lstrip()


class RealtimeEventEmitter:
    """Tiny event emitter retained for API compatibility."""

    def __init__(self) -> None:
        self._listeners: Dict[str, List[Callable]] = {}
        self._running = True

    def on(self, event: str, callback: Callable) -> None:
        self._listeners.setdefault(event, []).append(callback)

    def off(self, event: str, callback: Callable) -> None:
        listeners = self._listeners.get(event)
        if not listeners:
            return
        try:
            listeners.remove(callback)
        except ValueError:
            return
        if not listeners:
            self._listeners.pop(event, None)

    async def emit(self, event: str, *args, **kwargs) -> None:
        if not self._running:
            return
        for callback in list(self._listeners.get(event, [])):
            try:
                if inspect.iscoroutinefunction(callback):
                    await callback(*args, **kwargs)
                else:
                    callback(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                logger.error("Error in realtime listener for %s: %s", event, exc)

    def stop(self) -> None:
        self._running = False
        self._listeners.clear()


class FacebookRealtime:
    """DGW connection hosting the presence stream.

    ``message_handler`` receives ``(topic, payload_bytes)`` where ``topic`` is
    ``"presence"`` for contact presence updates.  ``on_presence`` receives the
    same snapshot as a typed dictionary without the legacy serialization.
    """

    _WS_HOST = "wss://gateway.facebook.com/ws"
    _APP_ID = "2220391788200892"

    def __init__(
        self,
        state: State,
        message_handler: Optional[Callable],
        *,
        on_presence: Optional[PresenceCallback] = None,
    ) -> None:
        self._state = state
        self._message_handler = message_handler
        self._on_presence_callback = on_presence
        self._emitter = RealtimeEventEmitter()
        self._dgw: Optional[DGWClient] = None
        self._presence: Optional[PresenceUnifiedClient] = None
        self._listen_task: Optional[asyncio.Task] = None
        self._transport_task: Optional[asyncio.Task] = None
        self._transport_reader: Optional[asyncio.Task] = None
        self._callback_task: Optional[asyncio.Task] = None
        self._callback_queue: Optional[asyncio.Queue] = None
        self._running = False
        self._closed_event = asyncio.Event()
        self._closed_reason: Optional[BaseException] = None

    @classmethod
    async def connect(
        cls,
        state: State,
        message_handler: Optional[Callable],
        *,
        presence: bool = True,
        report_availability: Optional[Availability] = None,
        on_presence: Optional[PresenceCallback] = None,
    ) -> "FacebookRealtime":
        """Open the DGW socket and, by default, its presence stream.

        Raises if the socket or the presence stream cannot be started; any
        partial transport is closed before the exception escapes.
        """
        instance = cls(state, message_handler, on_presence=on_presence)
        await instance._connect(
            presence=presence, report_availability=report_availability
        )
        return instance

    async def _connect(
        self,
        *,
        presence: bool,
        report_availability: Optional[Availability],
    ) -> None:
        config = DGWConfig(
            fb_id=str(self._state.user_id),
            device_id=self._state._mqttClientID,
            user_agent=self._state._userAgent,
            cookie_header=get_cookie_header(
                self._state._session, "https://www.facebook.com"
            ),
        )
        dgw = DGWClient(self._state._session, config)
        try:
            await dgw.connect()
        except BaseException as exc:
            self._closed_reason = exc
            self._closed_event.set()
            try:
                await dgw.close()
            except BaseException:  # noqa: BLE001 - preserve the original error
                pass
            await self._emitter.emit("error", exc)
            raise

        self._dgw = dgw
        self._running = True
        # Watch the transport immediately: the reader can fail before the
        # presence stream has finished establishing.
        self._start_transport_watch(dgw)
        self._start_callback_worker()

        try:
            if presence:
                self._presence = PresenceUnifiedClient(
                    dgw,
                    on_presence=self._on_presence,
                    on_status=self._on_status,
                    on_termination=self._on_termination,
                )
                await self._presence.start()
                if report_availability is not None:
                    try:
                        await self._presence.report_availability(report_availability)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "Could not report initial availability: %s", exc
                        )
                        await self._emitter.emit("error", exc)

            # The reader may have failed while we were starting the stream.
            if self._closed_event.is_set():
                reason = self._closed_reason
                if isinstance(reason, BaseException):
                    raise reason
                raise DGWError("DGW closed during startup")

            self._listen_task = asyncio.create_task(
                self._wait_loop(), name="fbchat-realtime-wait"
            )
            await self._emitter.emit("connected")
        except BaseException:
            # A failed or cancelled start must not leave a socket, a stream or
            # a callback worker behind for a later attempt to trip over.
            await self._cleanup()
            raise

    def _start_transport_watch(self, dgw: DGWClient) -> None:
        """Signal closure when the DGW reader task stops.

        The presence stream also reports termination through
        ``PresenceUnifiedClient``; this watcher is the transport-level fallback
        for a socket that dies without a stream-level notification.
        """
        reader = getattr(dgw, "_reader_task", None)
        if not isinstance(reader, asyncio.Task):
            return
        self._transport_reader = reader
        self._transport_task = asyncio.create_task(
            self._watch_transport(reader), name="fbchat-realtime-transport"
        )

    async def _watch_transport(self, reader: asyncio.Task) -> None:
        try:
            await reader
        except asyncio.CancelledError:
            # ``_cleanup`` cancels this watcher first; a reader that stopped
            # because the owner is shutting down is not a failure to report.
            if self._running and not self._closed_event.is_set():
                self._signal_closed(DGWError("DGW reader stopped"))
            return
        except BaseException as exc:  # noqa: BLE001
            self._signal_closed(exc)
            return
        self._signal_closed(None)

    def _start_callback_worker(self) -> None:
        """Start the single task that drains presence callbacks.

        A queue keeps callback ordering and bounds the number of live tasks;
        the previous implementation spawned one untracked task per update.
        """
        if self._callback_task is not None and not self._callback_task.done():
            return
        queue: asyncio.Queue = asyncio.Queue()
        self._callback_queue = queue
        self._callback_task = asyncio.create_task(
            self._run_callbacks(queue), name="fbchat-realtime-presence"
        )

    async def _run_callbacks(self, queue: asyncio.Queue) -> None:
        try:
            # ``_running`` lets a callback that calls ``stop`` end this task
            # even though ``_cleanup`` cannot cancel the task it is running in.
            while self._running:
                presence = await queue.get()
                try:
                    await self._emit_presence(presence)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.error("Presence dispatch failed: %s", exc)
                finally:
                    queue.task_done()
        except asyncio.CancelledError:
            raise

    async def _wait_loop(self) -> None:
        """Hold the listen task open until the connection closes."""
        await self._closed_event.wait()

    def _signal_closed(self, reason: Optional[BaseException]) -> None:
        """Publish the closure exactly once, preserving the first reason."""
        if self._closed_event.is_set():
            return
        self._closed_reason = reason
        self._closed_event.set()

    # -- presence callbacks --------------------------------------------
    def _on_presence(self, presence: Dict[str, PresenceUpdate]) -> None:
        if not self._running or self._closed_event.is_set():
            return
        queue = self._callback_queue
        if queue is None:
            return
        # Snapshot the mapping: PresenceUnifiedClient reuses its live dict.
        queue.put_nowait(dict(presence))

    async def _emit_presence(self, presence: Dict[str, PresenceUpdate]) -> None:
        payload = {
            "publishType": 2,
            "presenceUpdates": [
                {"userId": update.user_id, "presenceStatus": update.status}
                for update in presence.values()
            ],
        }
        data = json.dumps(payload).encode("utf-8")
        await self._emitter.emit("presence", presence)

        callback = self._on_presence_callback
        if callback is not None:
            try:
                result = callback(presence)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.error("Presence callback failed: %s", exc)

        handler = self._message_handler
        if handler is not None:
            try:
                result = handler("presence", data)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.error("Presence message handler failed: %s", exc)

    def _on_status(self, status: int) -> None:
        logger.debug("Presence stream status: %s", status)
        if status == FlowStatus.STOPPED:
            # A stopped stream is terminal even if the socket stays open; the
            # owner must open a fresh stream.
            self._signal_closed(DGWError("presence stream stopped"))

    def _on_termination(self, message: str) -> None:
        logger.info("Presence stream terminated: %s", message)
        self._signal_closed(DGWError(message) if message else None)

    # -- public API -----------------------------------------------------
    def set_message_handler(self, handler: Optional[Callable]) -> None:
        self._message_handler = handler

    def on(self, event: str, callback: Callable) -> None:
        self._emitter.on(event, callback)

    def off(self, event: str, callback: Callable) -> None:
        self._emitter.off(event, callback)

    async def wait_closed(self) -> Optional[BaseException]:
        """Wait for the presence stream or DGW socket to stop.

        Returns the failure that ended the connection, or ``None`` when it was
        stopped normally.  It never raises for a remote failure: the owner
        decides whether to reconnect.
        """
        await self._closed_event.wait()
        return self._closed_reason

    async def report_availability(self, availability: Availability) -> bool:
        if self._presence is None:
            return False
        return await self._presence.report_availability(availability)

    async def change_active_status(self, enabled: bool) -> bool:
        if self._presence is None:
            return False
        return await self._presence.change_active_status(enabled)

    def get_presence_map(self) -> Dict[str, PresenceUpdate]:
        if self._presence is None:
            return {}
        return self._presence.get_presence_map()

    def get_status(self, user_id: str) -> Optional[int]:
        if self._presence is None:
            return None
        return self._presence.get_status(user_id)

    async def stop(self) -> None:
        """Signal closure, then cancel owned tasks and close the transport."""
        self._running = False
        self._signal_closed(None)
        await self._cleanup()
        self._emitter.stop()

    async def _cleanup(self) -> None:
        """Best-effort teardown of everything this instance owns."""
        self._running = False
        current = asyncio.current_task()

        for attr in ("_listen_task", "_transport_task", "_callback_task"):
            task = getattr(self, attr)
            setattr(self, attr, None)
            if task is None or task is current or task.done():
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.debug("Realtime task stopped with an error: %s", exc)

        # A reader that already failed may hold an unretrieved exception if the
        # transport watcher was cancelled before it could observe it.
        reader, self._transport_reader = self._transport_reader, None
        if reader is not None and reader.done() and not reader.cancelled():
            try:
                reader.exception()
            except BaseException:  # noqa: BLE001 - cleanup must not raise
                pass

        queue, self._callback_queue = self._callback_queue, None
        if queue is not None:
            while True:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                else:
                    queue.task_done()

        presence, self._presence = self._presence, None
        if presence is not None:
            try:
                await presence.close()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("Presence stream close failed: %s", exc)

        dgw, self._dgw = self._dgw, None
        if dgw is not None:
            try:
                await dgw.close()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("DGW close failed: %s", exc)
