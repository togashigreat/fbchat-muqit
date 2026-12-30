"""Facebook Messenger uses Mqtt protocol to send and receive messages. This File handles Mqtt broker."""

from __future__ import annotations


import aiomqtt
import asyncio
import aiohttp
import inspect
import random
import json
import re

from asyncio import Task
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from yarl import URL


from .exception.errors import FBChatError

from .graphql import from_doc_id
from .state import State
from .logging.logger import get_logger
from .utils.utils import generate_uuid

logger = get_logger()


def generate_session_id() -> int:
    return random.randint(1, 2**53)


def get_cookie_header(session: aiohttp.ClientSession, url: str) -> str:
    return (
        session.cookie_jar.filter_cookies(URL(url)).output(header="", sep=";").lstrip()
    )


def get_random_reconnect_time() -> int:
    """Generate random reconnection time between 26-60 minutes"""
    min_time = 26 * 60 * 1000  # 26 minutes in milliseconds
    max_time = 60 * 60 * 1000  # 60 minutes in milliseconds
    return random.randint(min_time, max_time)


@dataclass(slots=True)
class Mqtt:
    _state: State = field()
    _mqttClient: aiomqtt.Client = field()
    _chat_on: bool = field()
    _foreground: bool = field()
    _sequence_id: int = field()

    _mqttClientID: str = field()
    _mqttAppID: str = field()
    _region: str = field()
    _sync_token: Any = field(default=None)

    _auto_reconnect: bool = field(default=True)
    _reconnect_task: Optional[Task] = field(default=None)
    _listen_task: Optional[Task] = field(default=None)
    _running: bool = field(default=False)
    _reconnecting: bool = field(default=False)

    _message_handler: Optional[Callable] = field(default=None)

    # Transport lifecycle.  These fields are intentionally optional so an
    # existing ``Mqtt(...)`` construction keeps working unchanged.
    _disconnect_callback: Optional[Callable] = field(default=None)
    _stopped: bool = field(default=False)
    _disconnect_notified: bool = field(default=False)
    _reader_generation: int = field(default=0)

    # Bounded recovery.  A reconnect cycle makes at most this many attempts;
    # the supervisor then gives up and signals completion instead of looping
    # forever.
    _max_reconnect_attempts: int = field(default=5)
    _reconnect_backoff_base: float = field(default=1.0)
    _reconnect_backoff_max: float = field(default=30.0)
    _reconnect_delay: float = field(default=2.0)
    _reconnect_interval: Optional[float] = field(default=None)
    _reconnect_wake: asyncio.Event = field(default_factory=asyncio.Event)
    _reconnect_done: asyncio.Event = field(default_factory=asyncio.Event)
    _reconnect_succeeded: Optional[bool] = field(default=None)
    _reconnect_failures: int = field(default=0)

    _stop_lock: Optional[asyncio.Lock] = field(default=None)
    _reconnect_lock: Optional[asyncio.Lock] = field(default=None)

    HOST = "edge-chat.facebook.com"  # Mqtt host for facebook
    iris_re = re.compile(rb'"irisSeqId":\s*"(\d+)"')
    first_re = re.compile(rb'"firstDeltaSeqId":\s*(\d+)')
    last_re = re.compile(rb'"lastIssuedSeqId":\s*(\d+)')
    tq_re = re.compile(rb'"tqSeqId":\s*"(\d+)"')
    sync_re = re.compile(rb'"syncToken":\s*"([^"]+)"')

    @classmethod
    async def connect(
        cls,
        state: State,
        chat_on: bool,
        foreground: bool,
        message_handler: Callable,
        update_presence: bool = True,
        auto_reconnect: bool = True,
        *,
        on_disconnect: Optional[Callable] = None,
        max_reconnect_attempts: int = 5,
        reconnect_backoff_base: float = 1.0,
        reconnect_backoff_max: float = 30.0,
        reconnect_delay: float = 2.0,
        reconnect_interval: Optional[float] = None,
        resume_from: Optional[tuple[int, Optional[str]]] = None,
    ) -> Mqtt:
        """Connect the Lightspeed MQTT transport.

        ``update_presence`` is deprecated and ignored: own presence is now
        reported over the DGW ``PresenceUnifiedJSON`` stream (see
        :mod:`fbchat_muqit.dgw.presence`). The legacy ``/orca_presence``
        publish was inert and has been removed.

        ``on_disconnect`` is optional and is invoked once per disconnect
        (unexpected drop, deliberate rotation, or ``stop``).  It exists so the
        owner can settle pending request futures; it may be a plain function
        or a coroutine function and receives the disconnect exception (or
        ``None`` when the disconnect was deliberate).  The Messenger client
        passes ``MessengerClient._on_mqtt_disconnect`` here.

        ``max_reconnect_attempts`` bounds one recovery cycle;
        ``reconnect_backoff_base``/``reconnect_backoff_max`` control the
        exponential delay between attempts, and ``reconnect_interval``
        overrides the random 26-60 minute proactive rotation interval
        (mainly useful for tests).

        ``resume_from`` seeds ``(sequence_id, sync_token)`` from a previous
        connection so the sync queue resumes with ``/messenger_sync_get_diffs``
        instead of starting at the current sequence.  Without it, deltas that
        arrived while the client was disconnected are never replayed.
        """

        # configuring mqtt client
        mqttClint = cls._make_client()

        sequence_id = (
            resume_from[0] if resume_from is not None
            else await cls._fetch_sequence_id(state)
        )

        # creating `Mqtt` class instance for handlling mqtt connections
        self = cls(
            _state=state,
            _mqttClient=mqttClint,
            _chat_on=chat_on,
            _foreground=foreground,
            _sequence_id=sequence_id,
            _mqttClientID=state._mqttClientID,
            _mqttAppID=state._mqttAppID,
            _region=state._region,
            _message_handler=message_handler,
            _auto_reconnect=auto_reconnect,
            _disconnect_callback=on_disconnect,
            _max_reconnect_attempts=max_reconnect_attempts,
            _reconnect_backoff_base=reconnect_backoff_base,
            _reconnect_backoff_max=reconnect_backoff_max,
            _reconnect_delay=reconnect_delay,
            _reconnect_interval=reconnect_interval,
        )

        self._mqttClient._client.tls_set()
        self._configure_mqtt_options()

        if resume_from is not None:
            # A token is what selects ``/messenger_sync_get_diffs``; without
            # one the server would start a fresh queue at the new sequence.
            self._sync_token = resume_from[1]

        # connect the mqtt client
        await self._mqttClient.__aenter__()

        if self._mqttClient._client.is_connected():
            logger.info("🔨 Successfully connected to MQTT broker")
            self._disconnect_notified = False
            await self._messenger_queue_publish()
            self._running = True
            self._reconnect_done.clear()
            self._reconnect_succeeded = None

            # run them in the background
            if self._auto_reconnect:
                self._reconnect_task = asyncio.create_task(self._schedule_reconnect())

            self._reader_generation += 1
            self._listen_task = asyncio.create_task(self.listen())

        return self

    @staticmethod
    def _make_client() -> aiomqtt.Client:
        """Build a fresh aiomqtt client (also a seam for offline tests)."""
        return aiomqtt.Client(
            hostname=Mqtt.HOST,
            identifier="mqttwsclient",
            clean_session=True,
            protocol=aiomqtt.ProtocolVersion.V31,
            transport="websockets",
            port=443,
            keepalive=60,
        )

    @staticmethod
    async def _fetch_sequence_id(state) -> int:
        """Fetch sequence ID."""
        params = {
            "limit": 1,
            "tags": ["INBOX"],
            "before": None,
            "includeDeliveryReceipts": False,
            "includeSeqID": True,
        }
        j = await state._graphql_requests(from_doc_id("1349387578499440", params))
        sequence_id = j[0]["viewer"]["message_threads"]["sync_sequence_id"]  # type: ignore
        logger.debug(f"fetched sequence id: {sequence_id}")
        return int(sequence_id)

    def _configure_mqtt_options(self) -> None:
        session_id = generate_session_id()
        region = self._region
        mqttClientID = self._mqttClientID
        mqttAppID = self._mqttAppID

        # The topics fbchat-muqit will listen to
        # with open("./fbchat_muqit/topics.json", "r") as f:
        #     data = json.loads(f.read())
        # topics = [i for i in data]
        # print(*topics)
        topics = [
            "/legacy_web",  # web related messages during graphql requests
            "/ls_req",  # used to publish message payloads
            "/ls_resp",  # receives response after pub to /ls_req
            "/t_ms",  # all kinds of message, message events received
            "/rtc_multi",
            # "/t_rtc_multi",  # receives group calls
            "/thread_typing",  # typing status update received
            "/orca_typing_notifications",  # Messenger notifi.
            "/orca_presence",  # receives users presence updates
            "/br_sr",
            "/friend_request",  # receives friend request notification
            "/friending_state_change",  # when friend request confirmed/removed
            "/friend_requests_seen",  # new friend request seen
            "/sr_res",
            "/webrtc",
            "/onevc",
            "/notify_disconnect",
            "/mercury",
            "/inbox",
            "/messaging_events",
            "/orca_message_notifications",
            "/pp",
            "/webrtc_response",
        ]
        username = {
            "u": self._state.user_id,
            "s": session_id,
            "chat_on": self._chat_on,
            "fg": self._foreground,
            "d": mqttClientID,
            "aid": mqttAppID,
            "st": topics,
            "pm": [],
            "cp": 3,
            "ecp": 10,
            "ct": "websocket",
            "mqtt_sid": "",
            "dc": "",
            "no_auto_fg": True,
            "gas": None,
            "pack": [],
            "p": None,
            "aids": None,
            "a": self._state._userAgent,
        }
        self._mqttClient._client.username_pw_set(json.dumps(username))

        headers = {
            "Cookie": get_cookie_header(
                self._state._session, "https://edge-chat.facebook.com/chat"
            ),
            "User-Agent": self._state._userAgent,
            "Origin": "https://www.facebook.com",
            "Host": self.HOST,
        }

        self._mqttClient._client.ws_set_options(
            path=f"/chat?region={region}&sid={session_id}&cid={mqttClientID}",
            headers=headers,
        )

    async def _messenger_queue_publish(self) -> None:
        # configure receiving messages.
        payload = {
            "sync_api_version": 10,
            "max_deltas_able_to_process": 1000,
            "delta_batch_size": 500,
            "encoding": "JSON",
            "entity_fbid": self._state.user_id,
        }
        if self._sync_token is None:
            topic = "/messenger_sync_create_queue"
            payload["initial_titan_sequence_id"] = str(self._sequence_id)
            payload["device_params"] = None
        else:
            topic = "/messenger_sync_get_diffs"
            payload["last_seq_id"] = str(self._sequence_id)
            payload["sync_token"] = self._sync_token

        await self._mqttClient.publish(topic, json.dumps(payload), qos=1)

    def _parse_meta(self, raw) -> dict:
        """Extract the resume cursor fields from a payload slice.

        This never mutates the transport state: the caller commits the values
        only after its message handler has succeeded.
        """

        def _as_int(match) -> Optional[int]:
            if match is None:
                return None
            value = match.group(1)
            return int(value)

        token_match = self.sync_re.search(raw)
        token = token_match.group(1) if token_match else None
        if isinstance(token, bytes):
            token = token.decode()

        return {
            "firstDeltaSeqId": _as_int(self.first_re.search(raw)),
            "lastIssuedSeqId": _as_int(self.last_re.search(raw)),
            "syncToken": token,
        }

    def _commit_meta(self, meta: dict) -> bool:
        """Atomically commit sequence id and sync token.

        The sequence cursor never moves backwards, and a missing token never
        clears the one already held.  This is what makes reconnect resume from
        the last successfully processed delta instead of silently starting
        over.
        """
        if not meta:
            return False

        sequence_id = meta.get("lastIssuedSeqId")
        if sequence_id is None:
            sequence_id = meta.get("firstDeltaSeqId")
        token = meta.get("syncToken")

        new_sequence_id = self._sequence_id
        if sequence_id is not None:
            if self._sequence_id is None or sequence_id > self._sequence_id:
                new_sequence_id = sequence_id

        new_token = token if token else self._sync_token

        changed = (
            new_sequence_id != self._sequence_id or new_token != self._sync_token
        )
        # Both values are assigned together, with no await in between, so a
        # cancellation cannot leave the cursor half-committed.
        self._sequence_id = new_sequence_id
        self._sync_token = new_token

        if not any(meta.values()):
            logger.debug("No seqId/syncToken found in payload slice")
        return changed

    def extract_meta(self, raw):
        """extracts sequence and sync token"""
        self._commit_meta(self._parse_meta(raw))

    async def listen(self):
        client = self._mqttClient
        if not client:
            raise FBChatError("Mqtt Client is not initialised cannot start listening!")
        generation = self._reader_generation
        logger.info("Starting MQTT listening loop to listen to events")
        failure: Optional[BaseException] = None
        try:
            async for message in client.messages:
                if self._stopped:
                    break
                if not self._running and not self._reconnecting:
                    break
                try:
                    # Parse first, but commit only after the handler succeeds.
                    meta = self._parse_meta(message.payload)

                    payload = message.payload  # type: ignore
                    topic = message.topic.value
                    if self._message_handler:
                        await self._message_handler(topic, payload)

                    # Atomic resume-cursor commit after callback success.  A
                    # handler that raises leaves the cursor untouched, so the
                    # unprocessed deltas are fetched again after reconnect.
                    self._commit_meta(meta)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(
                        "Failed to process MQTT message payload", exc_info=True
                    )
                    raise FBChatError(
                        "Failed to receive message payloads", original_exception=e
                    ) from e

        except asyncio.CancelledError:
            # normal shutdown, just exit silently
            logger.debug("MQTT listening loop cancelled")
            raise
        except Exception as e:
            failure = e
            logger.error(f"MQTT listening loop error: {e}")
        finally:
            logger.info("MQTT listening loop ended")

        # A stale reader (one a reconnect has already replaced) must not drive
        # another reconnect.  This also keeps the reader from cancelling the
        # listener that replaced it.
        if generation != self._reader_generation:
            return
        if not self._running or self._stopped:
            return

        await self._notify_disconnect(failure)
        if self._auto_reconnect:
            logger.info("MQTT stream ended; requesting reconnect...")
            self.request_reconnect()

    def parse_json(self, data):
        try:
            return json.loads(data)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse message payload as JSON: {e}")
            return {"raw_data": data}  # Return raw data instead of raising
        except Exception as e:
            logger.error(f"Unexpected error parsing JSON: {e}")
            return {"error": str(e), "raw_data": data}

    async def set_foreground(self, value):
        """Record foreground state locally.

        The legacy ``/foreground_state`` publish is not used by the current
        Messenger client; own presence is reported through the DGW
        ``PresenceUnifiedJSON`` stream instead.
        """
        self._foreground = value

    async def set_chat_on(self, value):
        """Record chat visibility locally (see :meth:`set_foreground`)."""
        self._chat_on = value

    # ------------------------------------------------------------------
    # Lifecycle helpers
    # ------------------------------------------------------------------
    def _get_stop_lock(self) -> asyncio.Lock:
        if self._stop_lock is None:
            self._stop_lock = asyncio.Lock()
        return self._stop_lock

    def _get_reconnect_lock(self) -> asyncio.Lock:
        if self._reconnect_lock is None:
            self._reconnect_lock = asyncio.Lock()
        return self._reconnect_lock

    async def _cancel_task(self, task: asyncio.Task | None):
        """Cancel an asyncio task if running, and await its cleanup.

        A task is never asked to await its own cancellation: the reader and
        the reconnect supervisor call this, and self-cancellation is exactly
        the bug this guard prevents.
        """
        if task is None or task.done():
            return
        if task is asyncio.current_task():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.debug("Background task raised during cancellation", exc_info=True)

    async def _close_client(self) -> None:
        client = self._mqttClient
        self._mqttClient = None
        if client is None:
            return
        try:
            await client.__aexit__(None, None, None)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"Error disconnecting MQTT client: {e}")

    async def _notify_disconnect(self, exc: Optional[BaseException] = None) -> None:
        """Invoke the optional disconnect callback exactly once per drop.

        The callback is where the owner settles pending request futures.  A
        callback that raises is logged and does not abort recovery.
        """
        if self._disconnect_notified:
            return
        self._disconnect_notified = True
        callback = self._disconnect_callback
        if callback is None:
            return
        try:
            result = callback(exc)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("MQTT disconnect callback failed", exc_info=True)

    def request_reconnect(self) -> None:
        """Signal the supervisor to reconnect now.

        Called from the reader task.  It only sets an event (and starts the
        supervisor if needed); it never cancels or awaits the current task.
        """
        if self._stopped or not self._running or not self._auto_reconnect:
            return
        self._reconnect_done.clear()
        self._reconnect_succeeded = None
        self._reconnect_wake.set()
        task = self._reconnect_task
        if task is None or task.done():
            try:
                self._reconnect_task = asyncio.create_task(self._schedule_reconnect())
            except RuntimeError:
                logger.debug("No running event loop; reconnect request ignored")

    async def wait_closed(self) -> Exception | None:
        """Wait for the reconnect supervisor to stop, not for one rotation."""
        task = self._reconnect_task or self._listen_task
        if task is not None:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
        if not self._stopped:
            return FBChatError("MQTT connection ended and did not recover")
        return None

    async def wait_for_reconnect(self, timeout: Optional[float] = None) -> bool:
        """Wait for the current reconnect cycle to finish.

        Returns ``True`` when the reconnect succeeded and ``False`` when the
        bounded attempt budget was exhausted, the transport was stopped, or
        ``timeout`` elapsed.
        """
        try:
            await asyncio.wait_for(self._reconnect_done.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return bool(self._reconnect_succeeded)

    async def stop(self):
        """Clean, idempotent disconnect from MQTT."""
        lock = self._get_stop_lock()
        async with lock:
            if self._stopped:
                return
            self._stopped = True
            self._running = False

            # Wake the supervisor so it cannot sleep through shutdown.
            self._reconnect_wake.set()

            # Settle pending request futures while the transport state is still
            # coherent.  This is the same callback used for an unexpected drop.
            await self._notify_disconnect(None)

            await self._cancel_task(self._reconnect_task)
            self._reconnect_task = None
            await self._cancel_task(self._listen_task)
            self._listen_task = None
            await self._close_client()
            self._reconnect_done.set()
            logger.info("Disconnected from MQTT")

    ###### mqtt reconnection Scheduled ######
    async def _reconnect_once(self) -> bool:
        """Perform one reconnection attempt, preserving the resume cursor."""
        lock = self._get_reconnect_lock()
        async with lock:
            if self._stopped or not self._running:
                return False

            self._reconnecting = True
            try:
                # Settle pending work once per disconnect.  Guarded by
                # ``_disconnect_notified`` so the reader and the supervisor
                # cannot both fire it.
                await self._notify_disconnect(None)

                # Stop the old reader unless this coroutine *is* the reader.
                current = asyncio.current_task()
                old_listener = self._listen_task
                if old_listener is not None and old_listener is not current:
                    await self._cancel_task(old_listener)
                self._listen_task = None

                # Disconnect current client
                await self._close_client()
                if self._stopped or not self._running:
                    return False

                if self._reconnect_delay > 0:
                    await asyncio.sleep(self._reconnect_delay)
                if self._stopped or not self._running:
                    return False

                self._mqttClientID = self._state._mqttClientID = generate_uuid()
                logger.debug(f"Generated new MQTT client ID: {self._mqttClientID}")

                # Resume from the cursor already held.  Do not re-fetch the
                # sequence id and do not clear the sync token: either would
                # silently skip deltas that were never processed.
                client = self._make_client()
                self._mqttClient = client

                # Reconnect with new configuration
                client._client.tls_set()
                self._configure_mqtt_options()
                await client.__aenter__()

                if self._stopped:
                    await self._close_client()
                    return False

                if not client._client.is_connected():
                    logger.warning("MQTT reconnect attempt did not connect")
                    await self._close_client()
                    return False

                logger.info("✅ MQTT reconnected successfully")

                logger.debug("Publishing messengee queue...")
                await self._messenger_queue_publish()
                logger.debug("Publishing messengee queue...")

                # Arm the callback for the *next* disconnect only once this
                # connection is fully established.
                self._disconnect_notified = False
                self._reader_generation += 1
                self._listen_task = asyncio.create_task(self.listen())
                logger.info("✅ Reconnected and restarted listen loop")
                return True
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"MQTT reconnect attempt failed: {e}")
                await self._close_client()
                return False
            finally:
                self._reconnecting = False

    async def _reconnect_with_retries(self) -> bool:
        """Run one bounded reconnect cycle.

        At most ``_max_reconnect_attempts`` attempts are made, separated by
        exponential backoff.  Returns ``True`` on the first success and
        ``False`` when the budget is exhausted or the transport stopped.
        """
        attempts = max(1, int(self._max_reconnect_attempts))
        for attempt in range(1, attempts + 1):
            if self._stopped or not self._running:
                return False

            if attempt > 1:
                delay = min(
                    self._reconnect_backoff_base * (2 ** (attempt - 2)),
                    self._reconnect_backoff_max,
                )
                if delay > 0:
                    logger.info(
                        f"Retrying MQTT reconnect in {delay:.1f}s "
                        f"(attempt {attempt}/{attempts})"
                    )
                    await asyncio.sleep(delay)

            if await self._reconnect_once():
                self._reconnect_failures = 0
                return True

            self._reconnect_failures += 1
            if self._stopped or not self._running:
                return False

        return False

    async def _schedule_reconnect(self):
        """Periodic rotation plus on-demand recovery.

        The supervisor wakes either when the proactive interval elapses or
        when the reader requests an immediate reconnect.  Each cycle is
        bounded; when a cycle exhausts its attempts the supervisor stops and
        sets ``_reconnect_done`` so an owner can observe the terminal state.
        """
        logger.debug("MQTT reconnect supervisor started")
        try:
            while self._running and not self._stopped:
                interval = self._reconnect_interval
                if interval is None:
                    interval = get_random_reconnect_time() / 1000  # ms -> seconds
                try:
                    await asyncio.wait_for(
                        self._reconnect_wake.wait(), timeout=interval
                    )
                except asyncio.TimeoutError:
                    logger.info("Reconnecting MQTT with new clientID...")
                else:
                    self._reconnect_wake.clear()
                    if self._stopped or not self._running:
                        break
                    logger.info("Reconnecting MQTT after a disconnect...")

                # Clear a request that arrived while we were already awake; a
                # new disconnect during the cycle will set it again.
                self._reconnect_wake.clear()
                self._reconnect_done.clear()
                self._reconnect_succeeded = None

                success = await self._reconnect_with_retries()

                self._reconnect_succeeded = success
                self._reconnect_done.set()
                if not success:
                    logger.error("MQTT reconnect attempts exhausted; giving up")
                    break
        except asyncio.CancelledError:
            logger.debug("MQTT reconnect supervisor cancelled")
            raise
        finally:
            self._reconnect_done.set()
            logger.debug("MQTT reconnect supervisor stopped")
