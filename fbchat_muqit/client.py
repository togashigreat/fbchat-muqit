from __future__ import annotations

import asyncio
import sys
from collections import OrderedDict
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from .dgw import Availability, PresenceUpdate
from .events.dispatcher import EventDispatcher, EventType
from .exception.errors import AuthenticationError, RealtimeError
from .facebook.client import FacebookClient
from .logging.logger import claim_global_logger, create_logger, disable_logger
from .messenger.client import MessengerClient
from .models.deltas.parser import ParsedEvent
from .realtime import FacebookRealtime
from .state import State

if TYPE_CHECKING:
    from .e2ee.session import E2EESessionConfig

__all__ = ["Client"]

# A callback may stop the client. Do not join the worker waiting for it.
_event_worker: ContextVar[asyncio.Task | None] = ContextVar("client_event_worker", default=None)


class Client:
    """Authenticated root client. One instance represents one account.

    Facebook operations live on ``facebook``, Messenger operations (ordinary
    and encrypted) live on ``messenger``, and event registration lives on
    ``events``.
    """

    def __init__(
        self,
        cookies_file_path: str | Path,
        userAgent: Optional[str] = None,
        proxy: Optional[str] = None,
        log_level="INFO",
        disable_logs=False,
        online=True,
        *,
        e2ee: bool | None = None,
        e2ee_config: E2EESessionConfig | None = None,
        mailbox_events: bool = False,
    ):
        """Create an authenticated client for one Facebook account.

        Args:
            cookies_file_path: Path to a JSON file exported by a browser cookie
                extension. The file must contain a logged-in Facebook session.
            userAgent: Optional user-agent override passed to the HTTP state.
            proxy: Optional HTTP proxy URL.
            log_level: Logger level name (for example ``"INFO"`` or ``"DEBUG"``).
            disable_logs: Silence the client's logger when ``True``.
            online: Advertise the account as active when presence connects.
            e2ee: Encrypted-messaging mode. ``None`` auto-starts E2EE when the
                default per-account store already exists and never registers a
                new device. ``True`` enables E2EE and allows first-run device
                registration when the store is empty. ``False`` disables E2EE;
                encrypted threads then fail instead of falling back to plaintext.
            e2ee_config: Explicit :class:`~fbchat_muqit.E2EESessionConfig`
                (store path, registration policy, timeouts). Passing a config
                enables E2EE unless ``e2ee=False`` is also set.
            mailbox_events: Subscribe to the E2EE metadata mailbox so live
                settings/admin changes arrive as events.
        """
        self._setup_windows_compatibility()
        self._cookies_file_path = cookies_file_path
        self._userAgent = userAgent
        self._proxy = proxy
        self._online = online
        self.logger = create_logger(log_level)
        claim_global_logger(self.logger)
        if disable_logs:
            disable_logger(self.logger)

        self._state: State | None = None
        self._uid = ""
        self._name = ""

        self._lifecycle_lock = asyncio.Lock()
        self._listening = False
        self._completion: asyncio.Future[Exception | None] | None = None
        self._events_queue: asyncio.Queue[ParsedEvent] | None = asyncio.Queue(maxsize=1000)
        self._dispatch_task: asyncio.Task | None = None
        self._shutdown_task: asyncio.Task | None = None
        self._watchers: set[asyncio.Task] = set()
        self._seen_messages: OrderedDict[tuple, None] = OrderedDict()
        self._realtime: FacebookRealtime | None = None
        self._availability = Availability.ACTIVE if online else None

        self.events = EventDispatcher(logger=self.logger, owner=self)
        self.messenger = MessengerClient(
            self,
            e2ee=e2ee,
            e2ee_config=e2ee_config,
            mailbox_events=mailbox_events,
        )
        self.facebook = FacebookClient(self)

    @property
    def uid(self) -> str:
        return self._uid

    @property
    def name(self) -> str:
        return self._name

    async def __aenter__(self) -> Client:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()

    @staticmethod
    def _setup_windows_compatibility():
        if sys.platform == "win32":
            selector = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
            if selector and not isinstance(asyncio.get_event_loop_policy(), selector):
                asyncio.set_event_loop_policy(selector())

    async def _authenticate(self) -> None:
        if self._state is None:
            state = await State.from_json_cookies(
                self._cookies_file_path, self._userAgent, self._proxy
            )
            if not state.is_logged_in():
                await state.close()
                raise AuthenticationError("The supplied cookies did not authenticate")
            self._state = state
            self._uid = str(state.user_id)
            self._name = state.user_name
            self.events._name = self._name

    async def start(self) -> None:
        """Authenticate for HTTP operations without starting live subscriptions."""
        async with self._lifecycle_lock:
            await self._authenticate()

    def _begin_events(self) -> None:
        if self._events_queue is None:
            self._events_queue = asyncio.Queue(maxsize=1000)
        if self._dispatch_task is None:
            self._dispatch_task = asyncio.create_task(
                self._dispatch_events(self._events_queue), name="fbchat-events"
            )

    async def connect(self) -> None:
        """Authenticate and start live services. Repeated calls are safe."""
        async with self._lifecycle_lock:
            if self._listening:
                return
            await self._authenticate()
            self._completion = asyncio.get_running_loop().create_future()
            self._begin_events()
            try:
                await self.messenger._start_mqtt(self._online)
                if not getattr(self.messenger._mqtt, "_running", True):
                    raise RealtimeError("The MQTT transport did not connect")
                if self.messenger._should_start_e2ee():
                    try:
                        await self.messenger._start_e2ee()
                    except Exception as exc:
                        # A store discovered by default must not take the whole
                        # client down; explicit E2EE enablement must fail loudly.
                        if self.messenger._e2ee_enabled is True or self.messenger._e2ee_config is not None:
                            raise
                        self._report_live_error("encrypted messaging", exc)
                await self._open_presence()
                if self.messenger._mailbox_events:
                    try:
                        mailbox = await self.messenger._get_mailbox()
                        if mailbox is None:
                            self._report_live_error("metadata mailbox", None)
                    except Exception as exc:
                        self._report_live_error("metadata mailbox", exc)
                self._listening = True
                self._enqueue_events([ParsedEvent(EventType.LISTENING, ())])
                self._watch(self._supervise_mqtt(), "fbchat-mqtt-supervisor")
                if self.messenger._managed_e2ee is not None:
                    self._watch(self.messenger._supervise_e2ee(), "fbchat-e2ee-supervisor")
                if self._realtime is not None:
                    self._watch(self._supervise_presence(), "fbchat-presence-supervisor")
            except BaseException:
                await self._stop_live()
                raise

    async def start_listening(self) -> None:
        """Alias for :meth:`connect`."""
        await self.connect()

    async def listen(self) -> None:
        """Listen until stopped or a required connection fails permanently."""
        await self.connect()
        completion = self._completion
        assert completion is not None
        try:
            error = await asyncio.shield(completion)
        except asyncio.CancelledError:
            await self.stop_listening()
            raise
        if error is not None:
            raise error

    def _watch(self, coroutine, name: str) -> None:
        task = asyncio.create_task(coroutine, name=name)
        self._watchers.add(task)

        def _finished(finished: asyncio.Task) -> None:
            self._watchers.discard(finished)
            if finished.cancelled():
                return
            error = finished.exception()
            if error is not None:
                self.logger.error(
                    f"Background task {name} failed: {error}", exc_info=error
                )

        task.add_done_callback(_finished)

    async def _supervise_mqtt(self) -> None:
        mqtt = self.messenger._mqtt
        if mqtt is None:
            return
        try:
            failure = await mqtt.wait_closed()
        except Exception as exc:
            failure = exc
        if self._listening and self.messenger._mqtt is mqtt:
            await self._terminal_failure("Messenger", failure)

    async def _open_presence(self) -> None:
        try:
            self._realtime = await FacebookRealtime.connect(
                self._state, None, report_availability=self._availability,
                on_presence=self._publish_presence,
            )
        except Exception as exc:
            self._report_live_error("presence", exc)

    async def _supervise_presence(self) -> None:
        while self._listening and self._realtime is not None:
            realtime = self._realtime
            await realtime.wait_closed()
            if not self._listening or self._realtime is not realtime:
                return
            self._realtime = None
            await realtime.stop()
            self._report_live_error("presence", None)
            for delay in (1, 2, 4):
                await asyncio.sleep(delay)
                if not self._listening:
                    return
                await self._open_presence()
                if self._realtime is not None:
                    if not self._listening:
                        # A stop raced the reconnect; do not leak the stream.
                        replaced, self._realtime = self._realtime, None
                        await replaced.stop()
                    break

    def _report_live_error(self, service: str, cause: Exception | None) -> None:
        self.logger.warning("%s unavailable%s", service, f" ({type(cause).__name__})" if cause else "")

    async def _terminal_failure(self, service: str, cause: Exception | None) -> None:
        self._report_live_error(service, cause)
        async with self._lifecycle_lock:
            if self._listening:
                await self._stop_live(error=RealtimeError(f"{service} could not recover"))

    async def _stop_live(
        self, *, error: Exception | None = None, caller_worker: asyncio.Task | None = None,
    ) -> None:
        self._listening = False
        current = asyncio.current_task()
        watchers = [task for task in self._watchers if task is not current]
        self._watchers.clear()
        for task in watchers:
            task.cancel()
        if watchers:
            await asyncio.gather(*watchers, return_exceptions=True)

        operations = [
            self.messenger._stop_mqtt,
            self.messenger._close_mailbox,
            self.messenger._close_lightspeed,
        ]
        if self._realtime is not None:
            operations.append(self._realtime.stop)
            self._realtime = None
        sessions = self.messenger._e2ee_sessions.copy()
        if self.messenger._managed_e2ee is not None:
            sessions.add(self.messenger._managed_e2ee)
            self.messenger._managed_e2ee = None
        operations.extend(session.close for session in sessions)
        try:
            for stop in operations:
                try:
                    await stop()
                except Exception as exc:
                    self._report_live_error("resource shutdown", exc)
        finally:
            self.messenger._routing_cache.clear()
            worker, self._dispatch_task = self._dispatch_task, None
            self._events_queue = None
            if worker is not None and worker is not caller_worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            if self._completion is not None and not self._completion.done():
                self._completion.set_result(error)

    async def _shutdown(self, *, close_state: bool, caller_worker: asyncio.Task | None) -> None:
        async with self._lifecycle_lock:
            try:
                await self._stop_live(caller_worker=caller_worker)
            finally:
                if close_state:
                    state, self._state = self._state, None
                    self._seen_messages.clear()
                    self.messenger._known_encrypted.clear()
                    if state is not None:
                        await state.close()

    async def stop_listening(self) -> None:
        """Stop live subscriptions while keeping HTTP authentication open."""
        await self._stop(close_state=False)

    async def close(self) -> None:
        """Close all owned live resources and the authenticated HTTP session."""
        await self._stop(close_state=True)

    async def _stop(self, *, close_state: bool) -> None:
        worker = _event_worker.get()
        task = self._shutdown_task
        if task is not None and not task.done():
            if worker is self._dispatch_task and worker is not None:
                # An external stop may already be joining this handler.
                return
            await asyncio.shield(task)
            if not close_state or self._state is None:
                return
        task = asyncio.create_task(self._shutdown(close_state=close_state, caller_worker=worker))
        self._shutdown_task = task
        await asyncio.shield(task)

    def run(self) -> None:
        """Run the listener from synchronous code; use ``await listen()`` in async code."""
        try:
            asyncio.run(self._runner())
        except KeyboardInterrupt:
            self.logger.info("Client interrupted")

    async def _runner(self) -> None:
        try:
            await self.listen()
        finally:
            await self.close()

    def _enqueue_events(self, events: list[ParsedEvent]) -> None:
        queue = self._events_queue
        if queue is None:
            return
        if len(events) > queue.maxsize - queue.qsize():
            raise RealtimeError("Client event queue full; event delivery may have a gap")
        for event in events:
            queue.put_nowait(event)

    async def _dispatch_events(self, queue: asyncio.Queue[ParsedEvent]) -> None:
        token = _event_worker.set(asyncio.current_task())
        try:
            while self._events_queue is queue:
                event = await queue.get()
                try:
                    # Events that arrive while the client is not listening are
                    # drained without firing callbacks, so an on-demand send
                    # cannot silently turn into a listener.
                    if self._listening:
                        await self._dispatch_received(event.eventType, *event.args)
                finally:
                    queue.task_done()
        finally:
            _event_worker.reset(token)

    async def _dispatch_received(self, event_type: EventType, *args) -> None:
        if event_type is EventType.MESSAGE and args:
            message = args[0]
            encrypted = bool(getattr(message, "is_e2ee", False))
            if encrypted:
                self.messenger._known_encrypted.add(message.thread_id)
            # Ordinary and encrypted stanza ids are distinct namespaces, so the
            # transport flag keeps their bounded replay windows apart while
            # still deduplicating an encrypted message replayed through another
            # encrypted path.
            key = (
                encrypted,
                message.thread_id,
                message.sender_id,
                getattr(message, "id", None),
            )
            if message.id:
                if key in self._seen_messages:
                    return
                self._seen_messages[key] = None
                if len(self._seen_messages) > 4096:
                    self._seen_messages.popitem(last=False)
            await self.events.dispatch(event_type, *args)
            if self._events_queue is not None:
                await self.events.dispatch(EventType.INCOMING_MESSAGE, message)
        else:
            await self.events.dispatch(event_type, *args)


    def _publish_presence(self, updates: dict[str, PresenceUpdate]) -> None:
        self._enqueue_events([ParsedEvent(EventType.CONTACT_PRESENCE, (updates,))])


    async def set_availability(self, availability: Availability) -> bool:
        """Set the account's advertised availability.

        Accepts an :class:`~fbchat_muqit.dgw.Availability` value (``ACTIVE``,
        ``IDLE`` or ``OFFLINE``). The presence connection is opened on demand
        when the client is not already listening. Returns whether the server
        acknowledged the update.
        """
        availability = Availability(availability)
        if not self._listening:
            await self.connect()
        self._availability = availability
        return self._realtime is not None and await self._realtime.report_availability(availability)

    def get_presence(self, user_id: str) -> Optional[int]:
        """Return the last known status code for ``user_id``, or ``None``."""
        return self._realtime.get_status(str(user_id)) if self._realtime else None

    def get_presence_map(self) -> dict[str, PresenceUpdate]:
        """Return the latest contact-presence snapshot keyed by user id."""
        return self._realtime.get_presence_map() if self._realtime else {}

    def get_contact_presence(self, *user_ids: str) -> dict[str, PresenceUpdate]:
        """Get observed presence for the requested contacts, without new requests."""
        current = self.get_presence_map()
        return {uid: current[uid] for uid in map(str, user_ids) if uid in current}
