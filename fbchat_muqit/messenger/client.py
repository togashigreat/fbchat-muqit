from __future__ import annotations

#fbchat_muqit/messenger/client.py 
"""
Messenger Client used to interact and perform Messenger related actions.
"""
import os
import time
import uuid
import json
import base64
import inspect
import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Dict, Optional, List, Tuple

import msgspec



from ..graphql import GraphQLProcessor, QueryRequest
from ..models.deltas.parser import MessageParser, Message, ParsedEvent
from ..models.themes import Theme
from ..models.stickers import StickerPack, parse_sticker_pack
from ..models.user import User, parse_user_graphql 

from ..muqit import Mqtt, get_cookie_header
from ..dgw.lightspeed import (
    DEFAULT_APP_ID,
    LightspeedClient,
    PinnedMessage,
    SYNC_GROUP_DEFAULT,
    SYNC_GROUP_E2EE,
    ThreadState,
)
from ..models.attachment import AttachmentType
from ..models.enums import ChatState, TypingState
from ..models.message import Mention, Mentions, MessageType
from ..exception.errors import (
    APIError,
    AttachmentError,
    E2EEThreadSettingsUnavailable,
    FBChatError,
    FacebookAPIError,
    LoginError,
    MessageDeliveryUnknownError,
    MessageNotSentError,
    MessageSendError,
    ParsingError,
    RealtimeError,
    ThreadError,
    ValidationError,
    handle_exceptions,
)
from ..utils.utils import generate_offline_threading_id, now
from ..models.thread import Thread, ThreadFolder, ThreadType, parse_thread_info
from ..models.thread_actions import ThreadEmoji, ThreadNickname, ThreadTheme
from ..models.messagesData import MessageData
from ..models.timestamps import utc_from_epoch
from ..events.dispatcher import EventType
from ..models.mqtt_response.send_message import extract_message_id_raw
from ..models.mqtt_response.search_message import parse_message_search 
from ..models.mqtt_response.create_group_thread import extract_thread_id_raw
from ..models.mqtt_response.e2ee_thread import (
    E2EEThreadProvisioned,
    parse_e2ee_thread_response,
)
from ..models.mqtt_response.response import LSResp
from ..e2ee.admin import AdminMessage, decode_backup_message
from ..e2ee.mailbox import E2EEMailbox
from ..models.thread_settings import ThreadSettings
from ..models.action_result import ActionResult

def _to_int(value) -> Optional[int]:
    """Best-effort integer conversion for thread ids from either namespace."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

def _normalize_media_list(value, name: str) -> list:
    if value is None:
        return []
    if isinstance(value, (str, bytes, os.PathLike)):
        return [value]
    try:
        return list(value)
    except TypeError as exc:
        raise ValidationError(f"{name} must be a value or a list of values") from exc


def _classify_e2ee_media(filename, data: bytes, content_type: str = ""):
    """Infer the E2EE media builder type and options from bytes/name/type."""
    from puremagic import from_string

    fallback_mime = (content_type or "").split(";", 1)[0].strip().lower()
    try:
        detected = from_string(data, True)
    except Exception:
        detected = ""
    mime = (detected or "").strip().lower() or fallback_mime
    if mime == "image/gif":
        return AttachmentType.GIF, {"mimetype": "image/gif"}
    if mime.startswith("image/"):
        return AttachmentType.IMAGE, {"mimetype": mime}
    if mime.startswith("video/"):
        return AttachmentType.VIDEO, {"mimetype": mime}
    if mime.startswith("audio/"):
        return AttachmentType.AUDIO, {"seconds": 0, "mimetype": mime}
    options = {
        "file_name": str(filename) if filename else "file",
        "mimetype": mime or "application/octet-stream",
    }
    return AttachmentType.FILE, options


class MessengerClient:
    def __init__(
        self,
        client,
        *,
        e2ee: bool | None = None,
        e2ee_config=None,
        mailbox_events: bool = False,
    ) -> None:
        self._client = client
        self.logger = client.logger
        self._mqtt: Optional[Mqtt] = None
        self._graphql = GraphQLProcessor()
        self._parser = MessageParser(self.logger)
        self._req_count = 0
        self._task_count = 0
        self._variance: float = 0

        self._pending_requests: dict[int, asyncio.Future[LSResp]] = {}

        # Unified ordinary/E2EE routing and session ownership.
        self._e2ee_enabled = e2ee
        self._e2ee_config = e2ee_config
        self._mailbox_events = mailbox_events
        self._managed_e2ee = None
        self._e2ee_sessions = set()
        self._e2ee_lock = asyncio.Lock()
        self._routing_cache: dict[str, tuple[Thread, float]] = {}
        self._known_encrypted: set[str] = set()

        # Thread settings on E2EE threads do not travel over MQTT ``/ls_req``:
        # the server rejects them there with "This thread is disabled".  They
        # are published as raw JSON on the DGW ``lightspeed`` stream with the
        # E2EE metadata sync group instead.
        self._lightspeed: Optional[LightspeedClient] = None
        self._sync_groups: Dict[str, int] = {}
        self._thread_keys: Optional[Dict[int, int]] = None
        self._thread_targets: Dict[str, Tuple[int, int]] = {}
        self._pinned_cache: Optional[Dict[int, tuple]] = None
        self._state_cache: Optional[Dict[int, ThreadState]] = None
        self._mailbox: Optional[E2EEMailbox] = None
        #: ``(sequence_id, sync_token)`` from the last MQTT connection, so a
        #: later ``connect()`` resumes the sync queue instead of skipping the
        #: deltas that arrived while the client was not listening.
        self._mqtt_resume: Optional[Tuple[int, Optional[str]]] = None

        # Lazy resources are created on first use.  The locks make concurrent
        # first-use calls (two routed operations at once, or a close racing a
        # getter) open/close the DGW connections exactly once.
        self._lightspeed_lock: Optional[asyncio.Lock] = None
        self._mailbox_lock: Optional[asyncio.Lock] = None
        self._mqtt_lock: Optional[asyncio.Lock] = None

    def _lazy_lock(self, name: str) -> asyncio.Lock:
        """Return the named lock, creating it on demand."""

        lock = getattr(self, name, None)
        if lock is None:
            lock = asyncio.Lock()
            setattr(self, name, lock)
        return lock

    def _get_task_id(self):
        task_count = self._task_count
        self._task_count += 1
        return task_count
    
    def _get_request_id(self):
        req_count = self._req_count
        self._req_count += 1 
        return req_count



    @handle_exceptions(FacebookAPIError)
    async def uploadFiles(self, file_path: Optional[List[str]] = None, file_url: Optional[List[str]] = None, voice_clip = True, full_data = False)-> List[int]:
        """Upload files to facebook and get their Ids.

        Args:
            file_path (List[str]): Local paths of files.
            file_url (List[str]): Urls of remote files.
            voice_clip (bool): Wether the file is an audio or not (default: `True`). No need to change it. 
            full_data (bool): If you want full data of the uploaded files set it `True` by deafult it is `False`

        Returns:
            List[int]: A list of Ids of the uploaded files.
        """
        if not self._client._state:
            raise FBChatError("State not initialized")
        if file_path:
            async with self._client._state.get_files_from_paths(file_path) as f:
                files_ids = await self._client._state._upload(f, voice_clip, full_data)
        elif file_url:
            file_data = await self._client._state.get_files_from_urls(file_url)
            files_ids = await self._client._state._upload(file_data)
        else:
            raise APIError("'file_path' or 'file_url' must be provided.")
        return files_ids

    async def _send_request(self, payload: dict, timeout: float = 10.0)->LSResp:
        """Publish a Lightspeed task and await its ``/ls_resp`` reply.

        The reply is correlated by ``request_id`` through
        :attr:`_pending_requests`.  The pending entry is removed on **every**
        exit — success, timeout, cancellation or a publish failure — so a late
        reply cannot resolve a future whose caller has already gone away.
        """
        request_id = payload["request_id"]
        if self._mqtt is None:
            # Nothing can answer: fail immediately instead of waiting out the
            # full timeout for a reply to a request that was never sent.
            raise FBChatError(
                "The Messenger transport is not connected; call start_listening() "
                "or connect() before performing this operation"
            )
        pending = getattr(self, "_pending_requests", None)
        if pending is None:
            pending = self._pending_requests = {}
        fut = asyncio.get_running_loop().create_future()
        pending[request_id] = fut

        try:
            if self._mqtt:
                await self._mqtt._mqttClient.publish(
                    "/ls_req", json.dumps(payload), qos=1
                )
            try:
                return await asyncio.wait_for(fut, timeout=timeout)
            except asyncio.TimeoutError:
                raise TimeoutError(
                    "Request timed out, did not receive a response"
                )
        finally:
            # Only remove our own future: request ids are monotonic, but an
            # identity check keeps a defensive fake client safe too.  A future
            # still pending after a publish failure is cancelled so it cannot
            # linger unattached.
            if pending.get(request_id) is fut:
                pending.pop(request_id, None)
            if not fut.done():
                fut.cancel()

    def _resolve_ls_response(self, payload: bytes) -> bool:
        """Decode one ``/ls_resp`` frame and resolve its pending future.

        Returns ``True`` when the frame decoded (whether or not a waiter was
        still present).  Decode failures are logged and reported as ``False``;
        they never escape the MQTT reader.
        """
        try:
            data = msgspec.json.decode(payload, type=LSResp, strict=False)
        except Exception:  # noqa: BLE001 - a bad frame must not kill the reader
            self.logger.error("Failed to parse /ls_resp payload", exc_info=True)
            return False
        pending = getattr(self, "_pending_requests", None)
        if pending is None:
            return True
        fut = pending.pop(data.request_id, None)
        if fut is not None and not fut.done():
            fut.set_result(data)
        return True

    def _fail_pending_requests(self, error: Exception) -> None:
        """Complete every waiting ``/ls_req`` future with ``error``.

        Used when the MQTT transport stops or disconnects.  Without this a
        caller would sit until its per-request timeout even though the reply
        can never arrive.
        """
        pending = getattr(self, "_pending_requests", None)
        if not pending:
            return
        for request_id, fut in list(pending.items()):
            pending.pop(request_id, None)
            if not fut.done():
                fut.set_exception(error)

    async def _on_mqtt_disconnect(self, *args, **kwargs) -> None:
        """MQTT disconnect hook (also used as ``Mqtt.connect(on_disconnect=...)``).

        The callback shape is deliberately permissive: the MQTT layer may call
        it with the disconnect exception/reason or with no argument at all.
        """
        cause = args[0] if args else kwargs.get("exc") or kwargs.get("reason")
        error = FBChatError("MQTT connection closed")
        if isinstance(cause, BaseException):
            error = FBChatError(
                "MQTT connection closed", original_exception=cause
            )
        self._fail_pending_requests(error)

    async def _start_mqtt(self, chat_on: bool) -> Mqtt:
        """Connect the Messenger MQTT transport, once.

        Args:
            chat_on: Whether the client should appear online (chat-on and
                foreground are both set from this flag, matching the existing
                listening behaviour).

        Returns:
            Mqtt: The connected transport (also stored as ``self._mqtt``).
        """
        if self._client._state is None:
            raise FBChatError("State not initialized")

        async with self._lazy_lock("_mqtt_lock"):
            if self._mqtt is not None:
                return self._mqtt

            connect_kwargs = {
                "state": self._client._state,
                "chat_on": chat_on,
                "foreground": chat_on,
                "message_handler": self._handle_mqtt_messages,
            }
            # The disconnect callback is coordinated with the MQTT transport
            # change.  Inspect first so this file keeps working on a transport
            # that has not grown the keyword yet, while still passing it to a
            # fake/test transport declared with ``**kwargs``.
            try:
                parameters = inspect.signature(Mqtt.connect).parameters
            except (TypeError, ValueError):
                parameters = {}
            accepts_kwargs = any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )
            if "on_disconnect" in parameters or accepts_kwargs:
                connect_kwargs["on_disconnect"] = self._on_mqtt_disconnect
            resume = getattr(self, "_mqtt_resume", None)
            if resume is not None and ("resume_from" in parameters or accepts_kwargs):
                connect_kwargs["resume_from"] = resume

            mqtt = await Mqtt.connect(**connect_kwargs)
            self._mqtt = mqtt
            if chat_on:
                await mqtt.set_chat_on(True)
                await mqtt.set_foreground(True)
            return mqtt

    async def _stop_mqtt(self) -> None:
        """Stop the Messenger MQTT transport, if connected.

        Idempotent.  Pending ``/ls_req`` futures are failed before the
        transport is torn down so no caller is left waiting for a reply that
        cannot arrive.
        """
        async with self._lazy_lock("_mqtt_lock"):
            mqtt = self._mqtt
            self._mqtt = None
            self._fail_pending_requests(FBChatError("MQTT connection closed"))
            if mqtt is not None:
                # Keep the resume cursor: without a token the next connect
                # starts a fresh queue at the current sequence and the deltas
                # that arrived meanwhile are lost.
                sequence = getattr(mqtt, "_sequence_id", None)
                token = getattr(mqtt, "_sync_token", None)
                if isinstance(sequence, int) and token:
                    self._mqtt_resume = (sequence, token)
                await mqtt.stop()

    async def _deliver_parsed_events(self, batch: List[ParsedEvent]) -> None:
        """Hand one parsed batch to the bound Client's event queue.

        The Client owns the queue through a **synchronous, atomic**
        ``_enqueue_events(batch)``.  That call is deliberately outside every
        parser exception handler: a full queue must propagate (backpressure),
        not be mistaken for a malformed payload.
        """
        self._client._enqueue_events(batch)

    async def _handle_mqtt_messages(self, topic: str, payload: bytes) -> None:
        """Parse one MQTT frame and enqueue the resulting events.

        ``/ls_resp`` frames are reply correlation, not events: they resolve the
        future created by :meth:`_send_request`.  Every other topic is parsed
        into a batch and handed to :meth:`_deliver_parsed_events` **after** the
        parse ``try`` block, so an overload error from the event queue is not
        swallowed as a parse failure.
        """
        if topic == "/ls_resp":
            self._resolve_ls_response(payload)
            return

        batch: List[ParsedEvent] = []
        try:
            if topic == "/t_ms" and b"deltas" in payload:
                for parsed_event in self._parser.parse_t_ms(payload):
                    if parsed_event is not None:
                        batch.append(parsed_event)
            else:
                parsed_event = self._parser.parse_all(topic, payload)
                if parsed_event is not None:
                    batch.append(parsed_event)
        except Exception:  # noqa: BLE001 - one bad frame must not stop the reader
            self.logger.error(
                f"Failed to parse payloads from Topic: {topic} "
                f"(payload len={len(payload)})",
                exc_info=True,
            )
            return

        if not batch:
            return
        # Outside the parser handler on purpose: QueueFull/overload propagates.
        await self._deliver_parsed_events(batch)


    async def _apply_setting(self, payload: dict, *, timeout: float = 10.0) -> dict:
        """Publish one Lightspeed task and report the server's verdict.

        The ``/ls_resp`` reply is a small step tree.  A task the server could not
        issue appears as ``["issueNewError", …, "<reason>", "<message>", …]``
        (for example ``"This thread is disabled"``).  Scanning for it is what
        lets a caller tell "applied" from "rejected"; without this the publish
        is fire-and-forget and a rejection is invisible.
        """
        response = await self._send_request(payload, timeout=timeout)
        try:
            body = json.loads(response.payload)
        except (TypeError, ValueError):
            return {"status": "unknown", "raw": response.payload}

        def find_error(node):
            if isinstance(node, list):
                if len(node) >= 2 and node[0] == 5 and node[1] == "issueNewError":
                    # [5, "issueNewError", code, id, reason, message, …]
                    reason = node[4] if len(node) > 4 else None
                    message = node[5] if len(node) > 5 else None
                    return message or reason
                for child in node:
                    found = find_error(child)
                    if found:
                        return found
            elif isinstance(node, dict):
                for child in node.values():
                    found = find_error(child)
                    if found:
                        return found
            return None

        error = find_error(body)
        if error:
            return {"status": "rejected", "message": error}
        return {"status": "accepted"}

    async def _send_action(self, payload: dict, *, timeout: float = 10.0) -> ActionResult:
        """Publish one action task and return the server's verdict.

        Same correlation and error scan as :meth:`_apply_setting`, exposed as
        the public :class:`~fbchat_muqit.models.action_result.ActionResult`.
        """
        verdict = await self._apply_setting(payload, timeout=timeout)
        if verdict.get("status") == "accepted":
            return ActionResult(accepted=True)
        return ActionResult(accepted=False, error=verdict.get("message"))

    async def _get_lightspeed(self) -> LightspeedClient:
        """Return the shared DGW ``lightspeed`` client, connecting on first use.

        Concurrent first-use calls share one connection; the lock is held
        across ``connect()`` so two routed operations cannot open two streams.
        """
        async with self._lazy_lock("_lightspeed_lock"):
            if self._lightspeed is not None:
                return self._lightspeed
            if self._client._state is None:
                raise FBChatError("State not initialized")
            state = self._client._state
            client = LightspeedClient(
                state._session,
                fb_id=str(state.user_id),
                device_id=state._mqttClientID,
                user_agent=state._userAgent,
                cookie_header=get_cookie_header(
                    state._session, "https://www.facebook.com"
                ),
                app_id=state._userAppID or DEFAULT_APP_ID,
            )
            await client.connect()
            self._lightspeed = client
            return self._lightspeed

    async def _close_lightspeed(self) -> None:
        """Close the shared ``lightspeed`` connection, if any.

        The lock makes close-vs-first-use deterministic: a getter either
        completes before the close or starts a fresh connection afterwards.
        """
        async with self._lazy_lock("_lightspeed_lock"):
            client = self._lightspeed
            self._lightspeed = None
            if client is not None:
                await client.close()

    async def _thread_key_map(self) -> Dict[int, int]:
        """WhatsApp thread JID → Facebook thread key, for E2EE threads.

        E2EE threads are *hybrid*: the Facebook thread key is a synthetic
        thread fbid, while the WhatsApp thread JID is the peer's user id (or
        the group id).  Lightspeed settings tasks must carry the Facebook
        thread key.  The mapping lives in LS database 95 and is read once per
        client.  A failure yields an empty map, so the caller keeps using the
        key it was given.
        """
        if self._thread_keys is not None:
            return self._thread_keys
        mapping: Dict[int, int] = {}
        try:
            client = await self._get_lightspeed()
            mapping = await client.sync_thread_keys()
        except Exception as exc:  # noqa: BLE001 - mapping is best effort
            self.logger.warning(f"Could not read E2EE thread mapping: {exc}")
        self._thread_keys = mapping
        return mapping

    async def _resolve_thread_target(self, thread_id: str) -> Tuple[int, int]:
        """Return ``(lightspeed_thread_key, sync_group)`` for a thread.

        Accepts either the WhatsApp thread JID (the peer's user id for a DM,
        which is what callers normally have) or the Facebook thread key.
        E2EE threads resolve to the Facebook thread key and sync group 95;
        everything else keeps the given id and group 1.
        """
        cached = self._thread_targets.get(thread_id)
        if cached is not None:
            return cached
        mapping = await self._thread_key_map()
        try:
            numeric = int(thread_id)
        except (TypeError, ValueError):
            numeric = None
        target = None
        if numeric is not None:
            if numeric in mapping:
                target = (mapping[numeric], SYNC_GROUP_E2EE)
            elif numeric in mapping.values():
                target = (numeric, SYNC_GROUP_E2EE)
        if target is None:
            group = await self._resolve_sync_group(thread_id)
            target = (numeric if numeric is not None else int(thread_id), group)
        self._thread_targets[thread_id] = target
        return target

    async def _resolve_sync_group(self, thread_id: str) -> int:
        """Pick the Lightspeed sync group a thread's settings belong to.

        E2EE threads (``folder == E2EE_CUTOVER``) use the E2EE metadata group;
        everything else uses the ordinary mailbox group.  The answer is cached
        per thread for the lifetime of the client.
        """
        cached = self._sync_groups.get(thread_id)
        if cached is not None:
            return cached
        sync_group = SYNC_GROUP_DEFAULT
        try:
            threads = await self.fetch_thread_info([thread_id])
        except Exception:  # noqa: BLE001 - fall back to the legacy group
            threads = ()
        if threads and threads[0].folder is ThreadFolder.E2EE:
            sync_group = SYNC_GROUP_E2EE
        self._sync_groups[thread_id] = sync_group
        return sync_group

    async def _publish_lightspeed_setting(
        self,
        *,
        thread_id: str,
        label: str,
        queue: str,
        payload: dict,
        sync_group: int,
        wait: bool,
    ):
        """Publish one setting task on the DGW ``lightspeed`` stream."""
        try:
            client = await self._get_lightspeed()
            result = await client.publish_setting(
                label=label, queue=queue, payload=payload, sync_group=sync_group
            )
        except Exception as exc:  # noqa: BLE001 - report instead of raising
            self.logger.warning(
                f"Lightspeed setting failed for thread {thread_id}: {exc}"
            )
            return {"status": "error", "message": str(exc)} if wait else None
        if not result.accepted:
            self.logger.warning(
                f"Lightspeed setting rejected for thread {thread_id}: "
                f"{result.error_message or result.error_reason}"
            )
        self._invalidate_thread_caches()
        return result.verdict() if wait else None

    async def _publish_legacy_task(
        self,
        *,
        label: str,
        queue: str,
        payload: dict,
        sync_group: int,
        app_id: str = "772021112871879",
        version_id: str = "9507618899363250",
        wait: bool = False,
    ):
        """Publish one Lightspeed task on the legacy MQTT path.

        Falls back to the DGW ``lightspeed`` stream when no MQTT listener is
        running, so thread actions work in either mode.
        """
        envelope = {
            "app_id": app_id,
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "failure_count": None,
                        "label": label,
                        "payload": json.dumps(payload),
                        "queue_name": queue,
                        "task_id": self._get_task_id(),
                    }
                ],
                "version_id": version_id,
            }),
            "request_id": self._get_request_id(),
            "type": 3,
        }
        if self._mqtt:
            if wait:
                verdict = await self._apply_setting(envelope)
                self._invalidate_thread_caches()
                return verdict
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(envelope), qos=1)
            self._invalidate_thread_caches()
            return None
        return await self._publish_lightspeed_setting(
            thread_id=str(payload.get("thread_key", "")),
            label=label,
            queue=queue,
            payload=payload,
            sync_group=sync_group,
            wait=wait,
        )

    async def _resolve_target_for(
        self, thread_id: str, sync_group: Optional[int]
    ) -> Tuple[int, int]:
        """Resolve ``(thread_key, sync_group)``, honouring an explicit group."""
        key, group = await self._resolve_thread_target(thread_id)
        if sync_group is not None:
            group = sync_group
        return key, group

    # -- E2EE mailbox ---------------------------------------------------
    def _e2ee_device_id(self) -> str:
        """The E2EE metadata device id (``<clientID>[:-2] + "_2"``)."""
        if self._client._state is None:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        return self._client._state._mqttClientID[:-2] + "_2"

    async def _fetch_mailbox_cursor(self, device_id: str) -> Tuple[int, Optional[str]]:
        """Resolve the E2EE mailbox cursor via ``FBMessengerMailboxQuery``."""
        if self._client._state is None:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        data = {
            "doc_id": "27889457080696458",
            "variables": json.dumps({"device_id_for_iris_subscription": device_id}),
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": "FBMessengerMailboxQuery",
            "server_timestamps": "true",
            "__a": "1",
        }
        result = await self._client._state._post(
            "https://www.facebook.com/api/graphql/", data=data, as_graphql=False
        )
        mailbox = (
            (result.get("data") or {}).get("get_fb_mailbox_for_iris_subscription")
            or {}
        )
        seq = int(mailbox.get("iris_inactive_subscription_uq_seq_id") or 0)
        return seq, mailbox.get("iris_inactive_subscription_domain")

    def _new_mailbox(self) -> E2EEMailbox:
        """Construct (but do not start) the E2EE mailbox for this account."""
        if self._client._state is None:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        state = self._client._state
        return E2EEMailbox(
            state._session,
            fb_id=str(state.user_id),
            device_id=self._e2ee_device_id(),
            user_agent=state._userAgent,
            cookie_header=get_cookie_header(
                state._session, "https://www.facebook.com"
            ),
            cursor_fetcher=self._fetch_mailbox_cursor,
            app_id=state._userAppID or DEFAULT_APP_ID,
            on_admin=self._on_mailbox_admin,
        )

    async def _get_mailbox(self) -> E2EEMailbox:
        """The live E2EE metadata mailbox, started on first use.

        Concurrent first-use calls share one subscription; the lock is held
        across ``start()`` so a mailbox is never subscribed twice.
        """
        async with self._lazy_lock("_mailbox_lock"):
            if self._mailbox is not None:
                return self._mailbox
            mailbox = self._new_mailbox()
            await mailbox.start()
            self._mailbox = mailbox
            return mailbox

    async def _close_mailbox(self) -> None:
        """Close the metadata mailbox, if started (idempotent)."""
        async with self._lazy_lock("_mailbox_lock"):
            mailbox = self._mailbox
            self._mailbox = None
            if mailbox is not None:
                await mailbox.close()

    async def get_thread_settings(self, thread_id: str) -> "ThreadSettings":
        """Read a thread's nickname / theme / quick-reaction settings.

        Supported for ordinary threads only, through the GraphQL thread view.

        **E2EE threads raise**
        :class:`~fbchat_muqit.exception.errors.E2EEThreadSettingsUnavailable`.
        Their settings are not exposed by any request this client knows: GraphQL
        returns ``customization_info: null`` / ``thread_theme: null``, and the
        metadata mailbox that carries the changes is a live feed with no
        history. Returning a locally accumulated value would look
        authoritative while being incomplete, so nothing is cached.

        Args:
            thread_id (str): The thread id, in either namespace.

        Raises:
            fbchat_muqit.exception.errors.E2EEThreadSettingsUnavailable: for
                an encrypted thread.
        """
        key, group = await self._resolve_thread_target(thread_id)
        if group == SYNC_GROUP_E2EE:
            raise E2EEThreadSettingsUnavailable(thread_id)

        threads = await self.fetch_thread_info([thread_id])
        settings = ThreadSettings(thread_key=key)
        if threads:
            thread = threads[0]
            if thread.participants_nickname:
                settings.nicknames = {
                    str(participant): str(nickname)
                    for participant, nickname in thread.participants_nickname.items()
                }
            theme = thread.thread_theme
            if isinstance(theme, dict):
                theme_id = theme.get("id") or theme.get("theme_fbid")
                settings.theme_fbid = str(theme_id) if theme_id is not None else None
            settings.observed = True
        return settings

    # -- inbound admin bubbles ------------------------------------------
    def _on_mailbox_admin(self, admin: AdminMessage) -> None:
        """Dispatch one decoded E2EE admin message as a thread event.

        Mirrors the non-E2EE ``/t_ms`` events: a nickname change becomes
        ``THREAD_NICKNAME_CHANGE``, a theme change ``THREAD_THEME_CHANGE`` and a
        quick-reaction change ``THREAD_EMOJI_CHANGE``, each with the same
        public model and a ``MessageData``.  Called from the mailbox reader
        task.

        The event goes through the bound Client's queue and dispatcher, just
        like MQTT events.
        """
        try:
            event_type, event, message = self._admin_event(admin)
        except Exception as exc:  # noqa: BLE001 - a bad admin must not kill the reader
            self.logger.warning(f"Could not build an event from an admin message: {exc}")
            return
        if event_type is None:
            return

        parsed_event = ParsedEvent(event_type, (event, message))
        self._client._enqueue_events([parsed_event])

    def _admin_event(self, admin: AdminMessage):
        """Map an admin message to ``(EventType, model, MessageData)``."""
        message = MessageData(
            id=admin.message_id or "",
            sender_id=admin.sender_id or "",
            folder="INBOX",
            timestamp=admin.timestamp_ms or 0,
            thread_id=admin.thread_key or 0,
        )
        if admin.kind == "nickname" and admin.participant_id is not None:
            event = ThreadNickname(
                nickname=admin.nickname or "",
                participant_id=str(admin.participant_id),
            )
            return EventType.THREAD_NICKNAME_CHANGE, event, message
        if admin.kind == "theme" and admin.theme is not None:
            theme = admin.theme
            event = ThreadTheme(
                theme_id=theme.theme_id or "",
                theme_name=theme.theme_name or "",
                theme_emoji=theme.theme_emoji or "",
                theme_type=str(theme.theme_type if theme.theme_type is not None else ""),
                theme_color=theme.theme_color or "",
                gradient=",".join(theme.gradient),
                accessibility_label=theme.accessibility_label or "",
            )
            return EventType.THREAD_THEME_CHANGE, event, message
        if admin.kind == "quick_reaction":
            event = ThreadEmoji(emoji=admin.quick_reaction or "", emoji_url="")
            return EventType.THREAD_EMOJI_CHANGE, event, message
        return None, None, None

    async def _fetch_message_otid_map(self, thread_id: str, limit: int = 50) -> Dict[str, str]:
        """``{message_id: offline_threading_id}`` for recent messages.

        Messenger exposes two ids per message: the ``mid.$…`` message id that
        ``fetch_thread_messages`` returns, and the decimal offline threading
        id (otid).  Thread-setting tasks address messages by the **otid**, so
        this maps one to the other.
        """
        if self._client._state is None:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        query = QueryRequest(
            doc_id="1860982147341344",
            query_params={
                "id": thread_id,
                "message_limit": limit,
                "load_messages": True,
                "load_read_receipts": False,
                "before": None,
            },
        )
        result = await self._client._state._post(
            "https://www.facebook.com/api/graphqlbatch/",
            data={"queries": self._graphql.queries_to_json(query)},
            as_graphql=True,
        )
        mapping: Dict[str, str] = {}

        def walk(node) -> None:
            if isinstance(node, dict):
                message_id = node.get("message_id")
                otid = node.get("offline_threading_id")
                if isinstance(message_id, str) and otid:
                    mapping[message_id] = str(otid)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(result)
        return mapping

    async def message_offline_threading_id(self, thread_id: str, message_id: str) -> str:
        """Return the offline threading id for ``message_id``.

        Accepts either form: a numeric otid is returned unchanged, and a
        ``mid.$…`` message id is looked up in the thread's recent messages.
        """
        if message_id.isdigit():
            return message_id
        mapping = await self._fetch_message_otid_map(thread_id)
        otid = mapping.get(message_id)
        if otid is None:
            raise FBChatError(
                f"Could not resolve an offline threading id for {message_id!r}; "
                "it may be older than the fetched message window"
            )
        return otid

    async def get_pinned_messages(self, thread_id: str) -> List["PinnedMessage"]:
        """Return the messages pinned in a thread.

        For E2EE threads this reads the Lightspeed database 95 snapshot, which
        is the only place E2EE pins are exposed (GraphQL reports none).  For
        ordinary threads the GraphQL thread view is used, and each entry is
        returned with the message id it holds there.

        Args:
            thread_id (str): The thread id, in either the Facebook or the
                WhatsApp (peer) namespace.

        Returns:
            List[PinnedMessage]: Pinned messages, oldest pin first.
        """
        key, group = await self._resolve_thread_target(thread_id)
        if group == SYNC_GROUP_E2EE:
            pins = await self._pinned_messages_by_key()
            return list(pins.get(key, ()))
        threads = await self.fetch_thread_info([thread_id])
        if not threads:
            return []
        return [
            PinnedMessage(message_id=str(message_id), timestamp_ms=0, thread_key=key)
            for message_id in (threads[0].pinned_messages or [])
        ]

    async def _fetch_thread_info_raw(self, thread_ids: List[str])->Tuple[Thread,...]:
        """Fetch and parse thread info **without** any E2EE overlay.

        This is the request/parse half of :meth:`fetch_thread_info`: it posts
        the ``MessengerGraphQLThreadFetcher`` batch and returns exactly what
        GraphQL reported.  In particular it does not call
        :meth:`_fill_e2ee_thread_state`, so pins and other Lightspeed-sourced
        state are never overlaid.  Callers that need routing evidence (is this
        thread in ``E2EE_CUTOVER``?) should use this, or :meth:`_classify_thread`.

        Unknown folder names are rejected by ``ThreadFolder(...)`` inside
        ``parse_thread_info``; that ``ValueError`` is wrapped in
        :class:`FBChatError`, so only positively known folders come back.

        Args:
            thread_ids (List[str]): Thread ids to fetch.

        Returns:
            Tuple[Thread, ...]: Parsed threads, in response order.
        """
        if not self._client._state:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")

        queries = (
                QueryRequest(
                    doc_id="3449967031715030",
                    query_params={
                        "id": thread_id,
                        "message_limit": 0,
                        "load_messages": False,
                        "load_read_receipts": False,
                        "before": None,
                    }) for thread_id in thread_ids
                )
        data = {
                "queries": self._graphql.queries_to_json(*queries),
                "batch_name": "MessengerGraphQLThreadFetcher"
                }
        try:
            result = await self._client._state._post(
                "https://www.facebook.com/api/graphqlbatch/",
                data=data,
                as_graphql=True,
            )
            return parse_thread_info(result)
        except Exception as e:
            raise FBChatError("Failed to fetch thread", original_exception=e)

    async def fetch_thread_info(self, thread_ids: List[str])->Tuple[Thread,...]:
        """
        Fetches multiple thread information by their thread Ids.

        Args:
            thread_ids (List[str]): List of thread Id to fetch threads info.

        Returns:
            Tuple[Thread]: Returns A Tuple of `Thread` objects containing thread info.
        """
        threads = await self._fetch_thread_info_raw(thread_ids)
        if len(threads) < len(thread_ids):
            # Some E2EE hybrid threads are absent from GraphQL's thread node
            # when addressed by peer id. Fill only missing ids from the
            # fail-closed E2EE fallback.
            by_id = {str(thread.thread_id): thread for thread in threads}
            resolved = []
            for requested in (str(value) for value in thread_ids):
                thread = by_id.get(requested)
                if thread is None:
                    thread = await self._e2ee_thread_fallback(requested)
                if thread is not None:
                    resolved.append(thread)
            threads = tuple(resolved)
        return await self._fill_e2ee_thread_state(threads)

    @staticmethod
    def _synthetic_e2ee_thread(thread_id: str) -> Thread:
        """Minimal routing view for an E2EE thread GraphQL did not expose."""
        return Thread(
            name="",
            thread_id=str(thread_id),
            message_count=0,
            image=None,
            thread_type=ThreadType.USER,
            folder=ThreadFolder.E2EE,
            participants_nickname=None,
            thread_admins=(),
            privacy_mode=0,
            approval_mode=0,
            group_approval_queue=(),
            joinable_mode=0,
            joinable_link=None,
            is_joined=True,
            is_pinned=False,
            all_participants=(),
            description=None,
            thread_theme=None,
        )

    async def _e2ee_thread_fallback(self, thread_id: str) -> Thread | None:
        """Classify an E2EE thread that GraphQL returned as missing/null.

        E2EE one-to-one threads are hybrid: Lightspeed database 95 maps the
        peer's WhatsApp user id to a synthetic Facebook thread key. GraphQL's
        ``MessengerGraphQLThreadFetcher`` can return ``message_thread: null``
        for these ids, so use that positive mapping (or an already observed
        encrypted message id) to route them over E2EE instead of failing or
        falling back to plaintext.
        """
        key = str(thread_id)
        if key in self._known_encrypted:
            return self._synthetic_e2ee_thread(key)
        mapping = await self._thread_key_map()
        try:
            numeric = int(key)
        except (TypeError, ValueError):
            return None
        if numeric in mapping or numeric in mapping.values():
            return self._synthetic_e2ee_thread(key)
        return None

    async def _classify_thread(self, thread_id: str) -> Thread:
        """Fetch one thread's raw GraphQL view for routing classification.

        This is the classification path for the Client: it returns the
        thread's folder exactly as GraphQL reports it, with no pin/state
        overlay.  A thread in ``ThreadFolder.E2EE`` is positively known to be
        an E2EE (``E2EE_CUTOVER``) thread; the concrete ordinary folders are
        ``INBOX``/``ARCHIVE``/``PENDING``/``SPAM``/``COMMUNITY``.  A missing
        thread, an unknown folder string, or the catch-all ``OTHER`` folder
        raises :class:`FBChatError` rather than guessing.

        Args:
            thread_id (str): The thread id to classify.

        Returns:
            Thread: The raw parsed thread.

        Raises:
            FBChatError: if the thread is missing or its folder is not a
                positively known :class:`ThreadFolder` value.
        """
        threads = await self._fetch_thread_info_raw([thread_id])
        positively_known = (
            ThreadFolder.INBOX,
            ThreadFolder.ARCHIVE,
            ThreadFolder.PENDING,
            ThreadFolder.SPAM,
            ThreadFolder.COMMUNITY,
            ThreadFolder.E2EE,
        )
        if threads:
            thread = threads[0]
            if isinstance(thread.folder, ThreadFolder) and thread.folder in positively_known:
                return thread
        else:
            thread = None

        # Some E2EE hybrid threads return ``message_thread: null`` from the
        # GraphQL thread fetcher when queried by the peer's user id.  Resolve
        # those from the LS hybrid mapping before refusing to route.
        fallback = await self._e2ee_thread_fallback(thread_id)
        if fallback is not None:
            return fallback

        if thread is None:
            raise FBChatError(
                f"No thread information returned for thread {thread_id!r}"
            )
        raise FBChatError(
            f"Thread {thread_id!r} has no positively known folder"
        )

    async def _fill_e2ee_thread_state(self, threads: Tuple[Thread, ...]) -> Tuple[Thread, ...]:
        """Fill in state GraphQL does not expose for E2EE threads.

        For an ``E2EE_CUTOVER`` thread the GraphQL view always reports
        ``is_pinned: false``, empty ``pinned_messages``, ``customization_info:
        null`` and ``thread_theme: null``.  Pins come from the Lightspeed
        database 95 snapshot; nicknames and theme come from the E2EE metadata
        mailbox's persisted state (read without starting a subscription, so
        this stays a pure read).  Anything never observed is left as GraphQL
        reported it.  Non-E2EE threads are returned unchanged.
        """
        e2ee = [thread for thread in threads if thread.folder is ThreadFolder.E2EE]
        if not e2ee:
            return threads
        pins_by_key: Dict[int, tuple] = {}
        key_map: Dict[int, int] = {}
        try:
            pins_by_key = await self._pinned_messages_by_key()
            key_map = await self._thread_key_map()
        except Exception as exc:  # noqa: BLE001 - GraphQL data is still usable
            self.logger.warning(f"Could not read E2EE pinned messages: {exc}")

        def rebuild(thread: Thread) -> Thread:
            if thread.folder is not ThreadFolder.E2EE:
                return thread
            numeric = _to_int(thread.thread_id)
            key = key_map.get(numeric, numeric) if numeric is not None else None
            if key is None:
                return thread
            pins = pins_by_key.get(key, ())
            return msgspec.structs.replace(
                thread,
                is_pinned=bool(pins),
                pinned_messages=[pin.message_id for pin in pins],
            )

        return tuple(rebuild(thread) for thread in threads)

    async def get_thread_state(self, thread_id: str) -> ThreadState:
        """Read per-thread mute / read-receipt / sharing state.

        For E2EE threads these values come from the Lightspeed database 95
        snapshot (GraphQL reports them only for ordinary threads).  For plain
        threads the same values are built from the GraphQL thread view.

        Args:
            thread_id (str): The thread id, in either namespace.
        """
        key, group = await self._resolve_thread_target(thread_id)
        if group == SYNC_GROUP_E2EE:
            states = await self._thread_states_by_key()
            return states.get(key, ThreadState(thread_key=key))

        threads = await self.fetch_thread_info([thread_id])
        if not threads:
            return ThreadState(thread_key=key)
        thread = threads[0]
        theme = thread.thread_theme if isinstance(thread.thread_theme, dict) else {}
        theme_id = theme.get("id") or theme.get("theme_fbid")
        return ThreadState(
            thread_key=key,
            theme_fbid=str(theme_id) if theme_id is not None else None,
        )

    async def _thread_states_by_key(self) -> Dict[int, ThreadState]:
        """``{facebook_thread_key: ThreadState}`` from LS database 95."""
        cached = self._state_cache
        if cached is not None:
            return cached
        client = await self._get_lightspeed()
        states = await client.fetch_thread_states()
        self._state_cache = states
        return states

    async def _pinned_messages_by_key(self) -> Dict[int, tuple]:
        """``{facebook_thread_key: (PinnedMessage, …)}`` from LS database 95."""
        cached = self._pinned_cache
        if cached is not None:
            return cached
        client = await self._get_lightspeed()
        mapping = await client.fetch_pinned_messages()
        self._pinned_cache = mapping
        return mapping

    def _invalidate_thread_caches(self) -> None:
        """Drop state read from Lightspeed after a write."""
        self._pinned_cache = None
        self._state_cache = None
        lightspeed = self._lightspeed
        if lightspeed is not None:
            invalidate = getattr(lightspeed, "invalidate_snapshots", None)
            if callable(invalidate):
                invalidate()

    async def fetch_thread_list(self, limit: int = 5, thread_folder: ThreadFolder = ThreadFolder.INBOX, before: Optional[int] = None)->Tuple[Thread,...]:
        """Fetch all threads from INBOX, ARCHIVE etc.

        Args:
            limit (int): The amount of Threads to fetch from the thread folder.
            thread_folder (str): The location of the threads such as INBOX, ARCHIVE, PENDING etc.
            before: A timstamp to fetch threads from. 
        Returns:
            Tuple[Thread, ...]: A Tuple of `Thread` objects is returned cointaining fetched thread information.
        """
        query = QueryRequest(
                doc_id="3426149104143726",
                query_params={
                    "limit": limit,
                    "tags": thread_folder.value,
                    "before": before,
                    "includeDeliveryReceipts": True,
                    "includeSeqID": False
                    }
                )
        data = {
                "queries": self._graphql.queries_to_json(query),
                "batch_name": "MessengerGraphQLThreadlistFetcher"
                }
        
        if self._client._state:
            try:
                result = await self._client._state._post("https://www.facebook.com/api/graphqlbatch/", data=data, as_graphql=True)
                return parse_thread_info(result[0]["viewer"]["message_threads"]["nodes"])
            except Exception as e:
                raise FBChatError("Failed to fetch thread folder", original_exception=e)
        else:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")



    async def fetch_thread_messages(
        self,
        thread_id: str,
        message_limit: int = 5,
        before: Optional[int] = None,
    ) -> List[Message] | None:
        """Fetch a thread's message history, newest first in the response order.

        Works for both ordinary and E2EE threads, and returns admin messages
        (theme / nickname / quick-reaction changes, system notices) as
        ``Message`` objects with ``message_type == MessageType.ADMIN_TEXT``.

        Two GraphQL requests are involved for an encrypted thread:

        * the regular thread-message query (doc ``1860982147341344``) for the
          text and attachment messages;
        * the backup-mailbox metadata query
          (``EBMessageMetadataQueryQuery``, doc ``29445702461704133``) for the
          admin bubbles, which the regular query does not return for those
          threads.

        The two are merged by timestamp and trimmed to ``message_limit``
        *timeline entries* — so a burst of settings changes can fill part of
        the window.  Ordinary threads need only the first query: their admin
        messages already arrive as ``GenericAdminTextMessage`` nodes.

        Args:
            thread_id (str): The Thread Id of the Thread to fetch messages from.
            message_limit (int): How many timeline entries to return.
            before (int): Only messages at or before this timestamp (ms).

        Returns:
            List[Message]: If succesfull returns a list of ``Message`` objects.
        """

        query = QueryRequest(
                doc_id="1860982147341344",
                query_params={
                    "id": thread_id,
                    "message_limit": message_limit,
                    "load_messages": True,
                    "load_read_receipts": True,
                    "before": before,
                    })

        data = {"queries": self._graphql.queries_to_json(query)}
        try: 
            if not self._client._state:
                raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
            result = await self._client._state._post("https://www.facebook.com/api/graphqlbatch/", data=data, as_graphql=True)
            try:
                messages = self._parser.parse_thread_message(
                    result, own_user_id=str(self._client._uid or "")
                )
                # The response states the thread's folder, so whether this is
                # an E2EE thread is known without another request.
                folder = self._thread_folder(result)
                return await self._merge_e2ee_admin_messages(
                    thread_id,
                    messages,
                    message_limit,
                    is_e2ee=folder == ThreadFolder.E2EE,
                )
            except Exception as e:
                self.logger.error("Failed to parse fetched response for thread messages, failure could be due to changes in response format")
                self.logger.debug(f"Failed to parse fetched response for thread messages. The response: {result}")
        except Exception as e:
            self.logger.error("Failed to fetch Thread Messages, Skipping it.", exc_info=e)

    @staticmethod
    def _thread_folder(payload) -> Optional[ThreadFolder]:
        """The thread's folder from a thread-message response, if present."""
        try:
            folder = payload[0]["message_thread"].get("folder")
        except (KeyError, IndexError, TypeError, AttributeError):
            return None
        if not isinstance(folder, str):
            return None
        try:
            return ThreadFolder(folder)
        except ValueError:
            return None

    #: ``EBMessageMetadataQueryQuery`` — the E2EE backup mailbox metadata query.
    #: It returns ``viewer.encrypted_backup.mailbox.deanon_messages_metadata``:
    #: one entry per message with an otid, a sort timestamp, the sender, and —
    #: for admin messages — the ``BackupMessage`` protobuf in plaintext.
    E2EE_MESSAGE_METADATA_DOC_ID = "29445702461704133"

    async def _facebook_thread_key(self, thread_id: str) -> int:
        """The LS thread key for ``thread_id``, from the cached mapping only.

        Unlike :meth:`_resolve_thread_target` this never queries GraphQL for the
        thread's folder, so a message fetch stays at one request for ordinary
        threads and two for E2EE ones.
        """
        mapping = await self._thread_key_map()
        numeric = _to_int(thread_id)
        if numeric is None:
            return int(thread_id)
        return mapping.get(numeric, numeric)

    async def _fetch_e2ee_admin_messages(
        self, thread_id: str, limit: int
    ) -> List[AdminMessage]:
        """Fetch an E2EE thread's admin messages from GraphQL.

        The regular thread-message query returns only ``UserMessage`` nodes for
        an encrypted thread, so admin bubbles come from the backup mailbox
        metadata query instead.  Its ``admin_message`` field is the
        ``BackupMessage`` protobuf **unencrypted**, so it needs no key material.

        Returns the newest ``limit`` admin messages, oldest first.
        """
        if self._client._state is None:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        key = await self._facebook_thread_key(thread_id)
        admins: List[AdminMessage] = []
        seen: set[str] = set()
        reference_timestamp = None
        # The endpoint caps a page at 100 entries; walk back until enough
        # admin messages are collected or the thread is exhausted.
        for _page in range(10):
            variables = {
                "data": {
                    "act_thread_id": str(thread_id),
                    "direction": "BEFORE",
                    "include_anonymized_messages": False,
                    "reference_timestamp": reference_timestamp,
                    "requested_messages": 100,
                    "server_thread_key": key,
                }
            }
            data = {
                "doc_id": self.E2EE_MESSAGE_METADATA_DOC_ID,
                "variables": json.dumps(variables),
                "fb_api_caller_class": "RelayModern",
                "fb_api_req_friendly_name": "EBMessageMetadataQueryQuery",
                "server_timestamps": "true",
                "__a": "1",
            }
            result = await self._client._state._post(
                "https://www.facebook.com/api/graphql/", data=data, as_graphql=False
            )
            entries = (
                (((result.get("data") or {}).get("viewer") or {})
                 .get("encrypted_backup") or {})
                .get("mailbox") or {}
            ).get("deanon_messages_metadata") or []
            if not entries:
                break
            for entry in entries:
                otid = entry.get("offline_threading_id")
                if not entry.get("is_admin_message") or not entry.get("admin_message"):
                    continue
                if otid and otid in seen:
                    continue
                try:
                    raw = base64.b64decode(entry["admin_message"], validate=True)
                except (ValueError, TypeError):
                    continue
                admin = decode_backup_message(raw)
                if admin is None:
                    continue
                if otid:
                    seen.add(otid)
                admins.append(
                    AdminMessage(
                        kind=admin.kind,
                        thread_key=key,
                        sender_id=admin.sender_id or entry.get("sender_id"),
                        message_id=admin.message_id or otid,
                        timestamp_ms=admin.timestamp_ms or _to_int(entry.get("sort_order_ms")),
                        participant_id=admin.participant_id,
                        nickname=admin.nickname,
                        theme=admin.theme,
                        quick_reaction=admin.quick_reaction,
                        instruction_key_id=admin.instruction_key_id,
                        raw_field=admin.raw_field,
                    )
                )
            if len(admins) >= limit:
                break
            oldest = entries[-1].get("sort_order_ms")
            if oldest is None or str(oldest) == str(reference_timestamp):
                break
            reference_timestamp = oldest
        admins.sort(key=lambda a: a.timestamp_ms or 0)
        return admins[-limit:] if limit else admins

    async def _merge_e2ee_admin_messages(
        self,
        thread_id: str,
        messages: List[Message],
        message_limit: int,
        *,
        is_e2ee: bool,
    ) -> List[Message]:
        """Merge E2EE admin bubbles into a fetched history.

        GraphQL's thread-message query returns only ``UserMessage`` nodes for
        an encrypted thread, so the admin bubbles are fetched separately from
        the backup mailbox metadata query and merged here, interleaved by
        timestamp.  Each becomes a ``Message`` with
        ``message_type == MessageType.ADMIN_TEXT``.

        Ordinary threads are returned unchanged: their admin messages already
        arrive as normal history nodes.  ``is_e2ee`` comes from the ``folder``
        in the message response itself, so no extra thread query is needed.
        """
        if not is_e2ee:
            return messages
        try:
            admins = await self._fetch_e2ee_admin_messages(thread_id, message_limit)
        except Exception as exc:  # noqa: BLE001 - text history is still usable
            self.logger.warning(f"Could not fetch E2EE admin messages: {exc}")
            return messages
        if not admins:
            return messages

        seen = {message.id for message in messages if message.id}
        thread_type = messages[0].thread_type if messages else ThreadType.USER
        merged = list(messages)
        for admin in admins:
            if admin.message_id and admin.message_id in seen:
                continue
            merged.append(self._admin_to_message(admin, thread_id, thread_type))
        merged.sort(key=lambda message: message.timestamp or utc_from_epoch(0))
        if message_limit and len(merged) > message_limit:
            merged = merged[-message_limit:]
        return merged

    def _admin_to_message(
        self, admin: AdminMessage, thread_id: str, thread_type: ThreadType
    ) -> Message:
        """Render one admin bubble as a ``Message``."""
        return Message(
            id=admin.message_id or "",
            text=admin.describe(
                own_user_id=str(self._client._uid or "") or None
            ),
            sender_id=str(admin.sender_id or ""),
            thread_id=str(thread_id),
            thread_type=thread_type,
            reaction=(),
            message_type=MessageType.ADMIN_TEXT,
            mentions=(),
            thread_folder=ThreadFolder.E2EE,
            thread_participants=None,
            attachments=(),
            timestamp=utc_from_epoch(admin.timestamp_ms),
            can_unsend=False,
            unsent=False,
            is_e2ee=True,
        )



    async def fetch_all_users(self)-> Dict[str, User]:
        """Fetch All User Threads The client is chatting with.

        Returns:
            Dict[str, User]: Returns a ``dict`` of 
        """
        data = {"viewer": self._client._uid}
        if not self._client._state:
            raise LoginError("Client not logged in - `State` is not initialized")
        try:
            result = await self._client._state._post("/chat/user_info_all", data=data, raw=True)
            return parse_user_graphql(result[result.index(b"{"):])

        except ParsingError as e:
                self.logger.error(str(e))
                raise
        except FBChatError as e:
            raise FBChatError("Failed to fetch all users info", original_exception=e)


    async def fetch_user_info(self, *user_ids)->Dict[str, User]:
        """Fetches Users info using their user Id. 
        
        Args:
            user_ids (str): Pass Any amout of user Ids to fetch their information.

        Returns: 
            Dict[str, User]: Returns a dict cointaining User objects as value and their User Id as key.
        """
        data = {f"ids[{i}]": user_id for i, user_id in enumerate(user_ids)}

        if not self._client._state:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        try:
            result = await self._client._state._post("/chat/user_info/", data=data, raw=True)
            payload = result[result.index(b"{"):]
            # self_parser.decoder.decode() is same as json.loads()
            return parse_user_graphql(self._parser.decoder.decode(payload))
        except ParsingError as e:
                self.logger.error(str(e))
                raise
        except Exception as e:
            raise APIError("Failed to fetch all users info", original_exception=e)


    async def fetch_message_info(self, message_id: str, thread_id: str)-> Message | None:
        """Fetch a specific message's information using the message's ids
        
        Args:
            message_id (str): Id of The message you want to fetch. 
            thread_id (str): The Thread Id where the message was sent. 

        Returns:
            Optional[Message]: Returns a ``Message`` object if succesfully fetches else returns None. 
        """
        query = QueryRequest(
                doc_id="1768656253222505",
                query_params={
                    "thread_and_message_id": {
                        "thread_id": thread_id,
                        "message_id": message_id
                        }
                    }
                )
        data = {"queries": self._graphql.queries_to_json(query)}
        try: 
            if not self._client._state:
                raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
            result = await self._client._state._post("https://www.facebook.com/api/graphqlbatch/", data=data, as_graphql=True)

            return self._parser.parse_message_from_graphql(result[0]["message"], thread_id)
        except ParsingError as e:
                self.logger.error(str(e))
                raise
        except Exception as e:
            self.logger.error(f"Failed to fetch message information. {e}")


    async def fetch_thread_themes(self)->List[Theme]:
        """Fetch available themes for Threads.

        Returns:
            List[Theme]: A List of ``Theme`` objects with Theme data is returned.
        """
        data = {
                "fb_api_caller_class": "RelayModern",
                "fb_api_req_friendly_name": "MWPThreadThemeQuery_AllThemesQuery",
                "variables": json.dumps({
                    "version": "default"
                    }),
                "server_timestamps": True,
                "doc_id": "24474714052117636",
                }

        if not self._client._state:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        r = await self._client._state._post("https://www.facebook.com/api/graphql/", data=data, raw=True)
        fetchedThemes = self._parser.themes_decoder.decode(r)
        return fetchedThemes.data.themes

    async def fetch_sticker_pack(
        self,
        pack_id: str,
        *,
        sticker_width: int = 128,
        sticker_height: int = 128,
        scale: int = 3,
    ) -> Optional[StickerPack]:
        """Fetch a sticker pack and its sticker metadata by pack id.

        This mirrors the Messenger sticker picker GraphQL query. It returns
        sticker ids, labels, preview/animation/sprite image URLs and dimensions;
        it does not download sticker bytes and does not resolve an encrypted
        sticker's ``receiver_fetch_id``.

        Args:
            pack_id: Sticker pack id.
            sticker_width: Requested sticker preview width in pixels.
            sticker_height: Requested sticker preview height in pixels.
            scale: Device pixel scale used by the sticker picker.

        Returns:
            Optional[StickerPack]: The parsed pack, or ``None`` when the pack
            does not exist or the response contains no pack.
        """
        if pack_id is None or not str(pack_id).strip():
            raise ValidationError("pack_id must be a non-empty string")
        for name, value in (
            ("sticker_width", sticker_width),
            ("sticker_height", sticker_height),
            ("scale", scale),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValidationError(f"{name} must be a positive integer")

        data = {
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": "CometStickerPickerPackContentRootQuery",
            "variables": json.dumps(
                {
                    "packID": str(pack_id),
                    "stickerWidth": sticker_width,
                    "stickerHeight": sticker_height,
                    "scale": scale,
                },
                separators=(",", ":"),
            ),
            "server_timestamps": True,
            "doc_id": "25236323532672635",
        }

        if not self._client._state:
            raise LoginError("Client is not logged in yet. `State` class is not initialised yet")
        r = await self._client._state._post(
            "https://www.facebook.com/api/graphql/", data=data, raw=True
        )
        return parse_sticker_pack(r)



    """ Send Method """
            
    def _send_message_verdict(self, payload: str) -> Tuple[Optional[str], Optional[str]]:
        """Read a send response as ``(message_id, error_text)``.

        Three outcomes are possible:

        * a positive acknowledgement carrying ``replaceOptimsiticMessage``
          (the server's optimistic id replacement) → ``(message_id, None)``;
        * an explicit refusal (``"Couldn't send"`` or an ``issueNewError``
          step) → ``(None, reason)``;
        * anything else — the ambiguous case — → ``(None, None)``.

        Keeping "ambiguous" distinct from "rejected" is what lets a caller opt
        into strict acknowledgement without changing the default behaviour.
        """
        if "Couldn't send" in payload:
            return (
                None,
                "Couldn't send the message. Could it be that you have provided "
                "a `User` thread Id?",
            )
        message_id = extract_message_id_raw(payload)
        if message_id:
            return message_id, None
        if "issueNewError" in payload:
            return None, "The server rejected the send request"
        return None, None

    async def _send_message_ordinary(self, text: str | None, thread_id: str, file_path: Optional[List[str]] = None, file_url: Optional[List[str]] = None, sticker: Optional[str] = None, reply_to_message: Optional[str] = None, files_ids: Optional[str] = None, mentions: Optional[List[Mention]] = None, forward_message_id: Optional[str] = None, forward_score: Optional[int] = None, *, _require_ack: bool = False)-> str | None:
        """
        Sends message to a messenger thread (User, Group etc.)

        Args:
            text (str): The text message you want to send.
            thread_id (str): The thread id of the Thread you want to send message.
            file_path (Optional[List[str]]): A list of local file paths such as Download/image.jpg, fav/music.mp3, video.mkv  etc.
            file_url (Optional[List[str]]): A list of file Urls if you want to send remote files.
            sticker (str): The id of the sticker you want to send.
            reply_to_message (str): The message ID you want to reply.
            mentions (Optional[List[Mention]]): pass a list of `Mention` objects including offset (start index of the name in the text), length (length of the user's name) and the user's Id if you want to mention a user.
            forward_message_id (Optional[str]): The ID of an existing message to forward. The
                server re-sends that message's content, so `text`, files and `sticker`
                are ignored when this is set. Takes precedence over `reply_to_message`.
            forward_score (Optional[int]): How many times the message has already been
                forwarded. Sent only with `forward_message_id`; the browser omits it
                unless the source message carried a score.
            _require_ack (bool): When ``True``, an explicit server refusal or a
                response with no positive acknowledgement raises
                :class:`FBChatError` instead of returning ``None``.  The
                default preserves the historical ``str | None`` contract.

        Returns:
            The id of the sent message, or ``None`` when the response carried
            no id and no error (delivery is unknown).
        """

        otid = generate_offline_threading_id()
        payload = {
            'thread_id': int(thread_id),
            'otid': otid,
            'source': 0,
            'send_type': 1,
            'sync_group': 1,
            'text': text,
            'initiating_source': 1,
            'skip_url_preview_gen': 0,
        }


        if mentions:
            if not isinstance(mentions[0], Mention):
                raise ValidationError("'mentions' must be a list of `Mention` objects")
            payload["mention_data"] = Mentions(mentions)._to_payload()
        if sticker:
            payload['send_type'] = 2
            payload['sticker_id'] = sticker
            payload['text'] = None

        if files_ids:
            payload["send_type"] = 3
            payload["attachment_fbids"] = files_ids

        if file_path:
            payload['send_type'] = 3
            file_ids = await self.uploadFiles(file_path=file_path) # returns list of uploaded id 
            payload['attachment_fbids'] = file_ids # get just uploaded file ids

        elif file_url:
            payload["send_type"] = 3
            file_ids = await self.uploadFiles(file_url=file_url)
            payload["attachment_fbids"] = file_ids

        tasks = [
            {
                'label': '46',
                'payload': payload,
                'queue_name': thread_id,
                'task_id': self._get_task_id(),
                'failure_count': None,
            },
            {
                'label': '21',
                'payload': {
                    'thread_id': int(thread_id),
                    'last_read_watermark_ts': now(),
                    'sync_group': 1,
                },
                'queue_name': thread_id,
                'task_id': self._get_task_id(),
                'failure_count': None,
            }
        ]
        
        if forward_message_id:
            # Forwarding is a server-side re-send of an existing message: the
            # browser sends send_type 5 with the source id and no text/files,
            # and keeps the original caption instead of regenerating it.
            payload['send_type'] = 5
            payload['forwarded_msg_id'] = forward_message_id
            payload['strip_forwarded_msg_caption'] = False
            # The server copies the source message's content, so a text body
            # sent alongside would conflict with it.
            payload['text'] = None
            if forward_score is not None:
                payload['forward_score'] = forward_score
        elif reply_to_message:
            payload['reply_metadata'] = {
                'reply_source_id': reply_to_message,
                'reply_source_type': 1,  # LSMessageReplySourceTypeV2.MESSAGE
                'reply_type': 0,         # EntMessageReplyType.REGULAR
                'reply_source_attachment_id': None,
            }
        
        form = {
            'app_id': '2220391788200892',
            'payload': {
                'tasks': tasks,
                'epoch_id': generate_offline_threading_id(),
                'version_id': '6120284488008082',
                'data_trace_id': None,
            },
            'request_id': self._get_request_id(),
            'type': 3,
        } 
        for task in form['payload']['tasks']:
            task['payload'] = json.dumps(task['payload'])
        
        form['payload'] = json.dumps(form['payload'])

        response = await self._send_request(form)
        # Prefer a subclass override, but fall back to the real verdict logic
        # for the minimal fakes used by the existing unit tests (they expose
        # only ``_send_request``/``_get_task_id``/``_get_request_id``).
        verdict = getattr(self, "_send_message_verdict", None)
        if callable(verdict):
            message_id, error = verdict(response.payload)
        else:
            message_id, error = MessengerClient._send_message_verdict(
                self, response.payload
            )
        if message_id is not None:
            return message_id
        if error is not None:
            self.logger.error(error)
            if _require_ack:
                raise FBChatError(error)
            return None
        if _require_ack:
            raise FBChatError(
                "The send request received no positive acknowledgement; "
                "message delivery is unknown"
            )
        return None
            
    async def send_quick_reaction(self, thread_id: str, emoji: str, emojj_size: int = 3):
        """Send a quick reaction emoji to a Thread.
        Args:
            emoji (str): The emoji you want to send.
            emojj_size (int): The size of the emoji (range: 1-3) by default it is 3. 
        """
        otid = generate_offline_threading_id()
        # Normal, large, larger
        if emojj_size > 3:
            emojj_size = 3 
        elif emojj_size < 1:
            emojj_size = 1

        tasks = [
            {
                "failure_count": None,
                "label": "46",  # Send message
                "payload": json.dumps({
                    "thread_id": int(thread_id),
                    "otid": str(otid),
                    "source": 65537,
                    "send_type": 1,  # Normal text/emoji send
                    "sync_group": 1,
                    "mark_thread_read": 1,
                    "text": emoji,
                    "hot_emoji_size": emojj_size,  # Key difference (quick tap)
                    "initiating_source": 1,
                    "skip_url_preview_gen": 0,
                    "text_has_links": 0,
                    "multitab_env": 0,
                }),
                "queue_name": str(thread_id),
                "task_id": self._get_task_id()
            },
            {
                "failure_count": None,
                "label": "21",  # Mark as read
                "payload": json.dumps({
                    "thread_id": int(thread_id),
                    "last_read_watermark_ts": now(),
                    "sync_group": 1
                }),
                "queue_name": str(thread_id),
                "task_id": self._get_task_id()
            }
        ]

        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": tasks,
                "version_id": "9507618899363250",  # EXACT from capture
                "data_trace_id": None
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }

        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def send_files(self, thread_id: str, file_ids: List[int]):
        """Send already-uploaded files (images, videos, attachments) by Id to a thread.

        Args:
            thread_id (str): The Id of the Thread to send message. 
            files_ids (List[int]): A list of file Ids. 
        """
        otid = generate_offline_threading_id()

        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "failure_count": None,
                        "label": "46",  # From captured payload
                        "payload": json.dumps({
                            "thread_id": int(thread_id),
                            "otid": str(otid),
                            "source": 65537,
                            "send_type": 3,  # File send
                            "sync_group": 1,
                            "mark_thread_read": 0,
                            "text": None,
                            "attachment_fbids": file_ids
                        }),
                        "queue_name": str(thread_id),
                        "task_id": self._get_task_id()
                    }
                ],
                "version_id": "9507618899363250",
                "data_trace_id": None
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }

        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def send_files_from_path(self, thread_id: str, file_paths: List[str]):
        """Send local files to Thread.
        
        Args: 
            thread_id (str): The Thread's Id to send files.
            file_paths (List[str]): A list of local file paths. 
        """
        file_ids = await self.uploadFiles(file_path=file_paths)
        await self.send_files(thread_id, file_ids) 

    async def send_files_from_url(self, thread_id: str, file_urls: List[str]):
        """Send remote files to a Thread using url of the file.

        Args:
            thread_id (str): The Thread Id to send the files to.
            file_urls (List[str]): A List of file urls. 
        """
        file_ids = await self.uploadFiles(file_url=file_urls)
        await self.send_files(thread_id, file_ids)

    _ROUTING_TTL = 60.0

    def e2ee_session(self, **kwargs):
        """Return an advanced manual E2EE session handle.

        The handle is lazy and can be awaited or used as an async context
        manager::

            async with client.messenger.e2ee_session(store_path=...) as e2ee:
                ...

        Normal applications should let :class:`~fbchat_muqit.Client` manage
        E2EE through ``e2ee`` / ``e2ee_config``; only one live E2EE session
        for an account may run in a process at a time. Accepts
        ``E2EESessionConfig`` fields (``store_path``, ``config`` and
        timeouts) as keyword arguments.
        """
        from ..e2ee.session import E2EESession

        kwargs.setdefault("peers", self._notify_peers)
        return E2EESession.lazy(self, **kwargs)

    async def _routed_thread(self, thread_id: str) -> Thread:
        """Classify ``thread_id`` from the server before any side effect."""
        thread_id = str(thread_id)
        if self._client._state is None:
            await self._client.start()
        cached = self._routing_cache.get(thread_id)
        now = time.monotonic()
        if cached is not None:
            thread, stamp = cached
            if thread.folder is ThreadFolder.E2EE or now - stamp < self._ROUTING_TTL:
                return thread
        thread = await self._classify_thread(thread_id)
        self._routing_cache[thread_id] = (thread, now)
        return thread

    def _reject_encrypted_downgrade(self, thread_id: str, thread: Thread) -> None:
        """Never send plaintext to a thread already observed as encrypted.

        Classification is the primary evidence, but an inbound encrypted
        message is independent evidence that the conversation is encrypted.
        A later ordinary classification must not silently downgrade it.
        """
        if (
            thread.folder is not ThreadFolder.E2EE
            and str(thread_id) in self._known_encrypted
        ):
            raise ThreadError(
                f"Thread {thread_id!r} was observed as encrypted; "
                "refusing an ordinary send"
            )

    @staticmethod
    def _action_outcome(result) -> "ActionResult":
        """Normalize an encrypted action's send result into ``ActionResult``."""
        from ..models.action_result import ActionResult

        if getattr(result, "acknowledged", False):
            return ActionResult(accepted=True)
        if not getattr(result, "handed_to_transport", False):
            return ActionResult(
                accepted=False, error="the action was not handed to the transport"
            )
        return ActionResult(accepted=False)

    async def resolve_thread(self, thread_id: str, *, refresh: bool = False) -> Thread:
        """Return a thread's server-reported view, used for transport routing.

        ``thread.is_e2ee`` tells you which transport a send will use.  An
        ordinary classification is reused briefly; an encrypted one never
        expires.  ``refresh=True`` forces a fresh server read.
        """
        if refresh:
            self._routing_cache.pop(str(thread_id), None)
        return await self._routed_thread(thread_id)

    async def is_encrypted(self, thread_id: str, *, refresh: bool = False) -> bool:
        """True when sends to ``thread_id`` use the encrypted session."""
        thread = await self.resolve_thread(thread_id, refresh=refresh)
        return thread.folder is ThreadFolder.E2EE

    async def _encrypted_peer(self, thread_id: str, thread: Thread) -> str:
        """Return the peer's bare user id for an encrypted one-to-one thread."""
        if thread.thread_type is not ThreadType.USER:
            raise ThreadError(
                f"Thread {thread_id!r} is encrypted, but encrypted group messaging "
                "is not implemented"
            )
        mapping = await self._thread_key_map()
        for candidate in (thread_id, thread.thread_id):
            try:
                numeric = int(candidate)
            except (TypeError, ValueError):
                continue
            if numeric in mapping:
                return str(numeric)
            for whatsapp_jid, facebook_key in mapping.items():
                if facebook_key == numeric:
                    return str(whatsapp_jid)
        raise ThreadError(
            f"Cannot determine the encrypted peer for thread {thread_id!r}; "
            "refusing to send without a verified destination"
        )

    def _active_e2ee_session(self) -> E2EESession | None:
        if self._managed_e2ee is not None:
            return self._managed_e2ee
        for session in tuple(self._e2ee_sessions):
            if getattr(session, "_closed", False) or getattr(session, "closed", False):
                continue
            return session
        return None

    async def _ensure_e2ee_session(self) -> E2EESession:
        active = self._active_e2ee_session()
        if active is not None:
            return active
        if self._e2ee_enabled is False:
            raise RealtimeError(
                "Encrypted messaging is disabled for this client; "
                "construct Client(..., e2ee=True) to enable it"
            )
        if self._client._state is None:
            await self._client.start()
        self._client._begin_events()
        await self._start_e2ee()
        assert self._managed_e2ee is not None
        if self._client._listening and not any(
            task.get_name() == "fbchat-e2ee-supervisor" for task in self._client._watchers
        ):
            self._client._watch(self._supervise_e2ee(), "fbchat-e2ee-supervisor")
        return self._managed_e2ee

    async def _ensure_ordinary_transport(self) -> None:
        """Start the ordinary transport on demand for a one-off write."""
        self._client._begin_events()
        if self._mqtt is None:
            await self._start_mqtt(self._client._online)

    @staticmethod
    def _accepted(result) -> str:
        """Return the message id only when the server positively accepted it."""
        message_id = getattr(result, "message_id", None)
        if not getattr(result, "devices", ()):
            raise MessageNotSentError(
                "No recipient devices were available for the encrypted send"
            )
        if not getattr(result, "handed_to_transport", False):
            raise MessageNotSentError(
                "The encrypted message was not handed to the transport"
            )
        if not getattr(result, "acknowledged", False):
            raise MessageDeliveryUnknownError(
                "The encrypted message was submitted but the server did not "
                "confirm it; delivery is unknown",
                message_id=message_id,
            )
        return message_id

    @staticmethod
    def _reply_target(value, sender=None):
        """Normalise a reply argument into ``(target, sender)`` for the session."""
        if value is None or isinstance(value, str):
            return value, sender
        if getattr(value, "is_e2ee", False):
            return value, None
        message_id = getattr(value, "id", None)
        if not message_id:
            raise ValidationError("reply target has no message id")
        return message_id, getattr(value, "sender_id", None)

    async def _fetch_e2ee_media_url(self, url: str):
        """Download one public media URL for encrypted upload."""
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValidationError("file_url entries must be http(s) URLs")
        if self._client._state is None:
            await self._client.start()
        from ..e2ee.media.source import MAX_MEDIA_BYTES

        try:
            files = await self._client._state.get_files_from_urls([url])
        except Exception as exc:
            raise ValidationError(f"failed to fetch media URL: {exc}") from exc
        if len(files) != 1:
            raise ValidationError("media URL fetch did not return one file")
        filename, content, content_type = files[0]
        if isinstance(content, str):
            raise ValidationError("media URL fetch did not return bytes")
        data = bytes(content)
        if len(data) > MAX_MEDIA_BYTES:
            raise ValidationError(
                f"media URL content is larger than {MAX_MEDIA_BYTES} bytes"
            )
        if not filename:
            filename = Path(url.split("?", 1)[0].split("#", 1)[0]).name or "download"
        return str(filename), data, str(content_type or "")

    async def send_message(
        self,
        text: str | None,
        thread_id: str,
        file_path=None,
        file_url=None,
        sticker=None,
        reply_to_message=None,
        files_ids=None,
        mentions=None,
        forward_message_id=None,
        forward_score=None,
        *,
        _require_ack: bool = False,
        reply_to_sender=None,
        is_url: bool = False,
    ) -> str:
        """Send to an ordinary or encrypted thread, choosing the transport.

        The thread is classified from the server first.  A positively encrypted
        thread is sent through the encrypted session; anything else uses the
        ordinary Messenger path.  An unclassifiable thread raises rather than
        guessing a transport.

        ``is_url=True`` asks an encrypted thread to send ``text`` as an
        Armadillo link-preview card.  The URL is resolved with one GET for its
        title, description and Facebook identifier; on failure it falls back
        to a normal encrypted text message.  Ordinary threads ignore this flag
        and send normally.

        On an encrypted thread, ``file_path`` accepts local media sources
        (images, GIFs, videos, audio, documents, stickers) and ``file_url``
        accepts public http(s) URLs for the same kinds.  A caption is sent as
        one paired media+caption action and multiple files share Messenger's
        media-group metadata; mentions apply to the caption text and
        ``reply_to_message`` to the paired media.  ``sticker`` accepts a local
        path, bytes, file-like object or URL; a server sticker id cannot be
        encrypted.  Server-side ``files_ids`` are rejected because their bytes
        are unavailable for encryption.

        Returns the accepted message id.  Raises ``MessageNotSentError``
        when nothing was sent, and ``MessageDeliveryUnknownError`` when the
        message was submitted but no positive acknowledgement arrived.
        """
        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is ThreadFolder.E2EE:
            if files_ids:
                raise MessageSendError(
                    "Encrypted threads cannot use server-side files_ids; "
                    "pass local file_path or file_url sources"
                )
            if forward_message_id:
                raise MessageSendError(
                    "Encrypted threads cannot forward by message id; "
                    "use forward_message(message, thread_id)"
                )
            if text is not None and not isinstance(text, str):
                raise ValidationError("text must be a str or None")
            if sticker is not None and (file_path or file_url):
                raise ValidationError(
                    "sticker cannot be combined with file_path or file_url"
                )
            peer = await self._encrypted_peer(str(thread_id), thread)
            reply_to, reply_sender = self._reply_target(reply_to_message, reply_to_sender)
            if isinstance(reply_to, str) and not reply_sender:
                raise ValidationError(
                    "Replying by message id on an encrypted thread requires "
                    "reply_to_sender=<author id>"
                )
            triples = None
            if mentions:
                triples = tuple(
                    (m.user_id, m.offset, m.length) if isinstance(m, Mention) else m
                    for m in mentions
                )

            media_items: list[tuple[str, object, dict]] = []
            caption_text = text if isinstance(text, str) and text else None
            if sticker is not None:
                if isinstance(sticker, (bytes, bytearray, memoryview)):
                    sticker_source = bytes(sticker)
                elif isinstance(sticker, str) and sticker.startswith(
                    ("http://", "https://")
                ):
                    _filename, sticker_source, _ctype = (
                        await self._fetch_e2ee_media_url(sticker)
                    )
                elif isinstance(sticker, (str, os.PathLike)):
                    if not Path(sticker).is_file():
                        raise MessageSendError(
                            "Encrypted sticker sends require a local image path, "
                            "bytes, or URL"
                        )
                    sticker_source = sticker
                elif hasattr(sticker, "read"):
                    sticker_source = sticker
                else:
                    raise MessageSendError(
                        "Encrypted sticker sends require a local image path, "
                        "bytes, or URL"
                    )
                media_items.append((AttachmentType.STICKER, sticker_source, {}))
                # Match ordinary send_message: stickers do not carry text.
                caption_text = None
            else:
                raw_media: list[tuple[str | None, bytes, str]] = []
                if file_path:
                    from ..e2ee.media.source import read_media_source

                    for source in _normalize_media_list(file_path, "file_path"):
                        data = read_media_source(source)
                        filename = (
                            Path(source).name
                            if isinstance(source, (str, os.PathLike))
                            else None
                        )
                        raw_media.append((filename, data, ""))
                elif file_url:
                    for url in _normalize_media_list(file_url, "file_url"):
                        filename, data, content_type = (
                            await self._fetch_e2ee_media_url(url)
                        )
                        raw_media.append((filename, data, content_type))
                for filename, data, content_type in raw_media:
                    kind, options = _classify_e2ee_media(
                        filename, data, content_type
                    )
                    media_items.append((kind, data, options))

            if not media_items and caption_text is None:
                raise ValidationError("text is required for an encrypted thread")
            if media_items and triples and not caption_text:
                raise ValidationError(
                    "mentions require text with an encrypted media message"
                )
            session = await self._ensure_e2ee_session()
            from ..e2ee.send import E2EESendError, SendRejectedError

            if media_items:
                try:
                    result = await session.send_media_group(
                        peer,
                        media_items,
                        caption=caption_text,
                        mentions=triples if caption_text else None,
                        reply_to=reply_to,
                        reply_to_sender=reply_sender,
                    )
                except SendRejectedError as exc:
                    raise MessageSendError(
                        f"The server rejected the media: {exc}"
                    ) from exc
                except E2EESendError as exc:
                    raise MessageNotSentError(str(exc)) from exc
                return self._accepted(result)

            preview = None
            if is_url and not mentions:
                from ..e2ee.link_preview import resolve_link_preview

                try:
                    preview = await resolve_link_preview(
                        getattr(self._client._state, "_session", None),
                        text,
                    )
                except Exception as exc:
                    self.logger.warning(
                        "Could not resolve URL preview; sending text instead: %s",
                        exc,
                    )

            try:
                if preview is not None:
                    result = await session.send_link_share(
                        peer,
                        preview.url,
                        title=preview.title,
                        description=preview.description,
                        identifier=preview.identifier,
                        is_facebook=preview.is_facebook,
                        reply_to=reply_to,
                        reply_to_sender=reply_sender,
                    )
                else:
                    result = await session.send_text(
                        peer,
                        text,
                        reply_to=reply_to,
                        reply_to_sender=reply_sender,
                        mentions=triples,
                    )
            except SendRejectedError as exc:
                raise MessageSendError(f"The server rejected the message: {exc}") from exc
            except E2EESendError as exc:
                raise MessageNotSentError(str(exc)) from exc
            return self._accepted(result)

        await self._ensure_ordinary_transport()
        reply_id, _ = self._reply_target(reply_to_message, reply_to_sender)
        if reply_id is not None and not isinstance(reply_id, str):
            reply_id = getattr(reply_id, "message_id", None) or getattr(
                reply_id, "id", None
            )
        return await self._send_message_ordinary(
            text,
            str(thread_id),
            file_path=file_path,
            file_url=file_url,
            sticker=sticker,
            reply_to_message=reply_id,
            files_ids=files_ids,
            mentions=mentions,
            forward_message_id=forward_message_id,
            forward_score=forward_score,
            _require_ack=True,
        )

    async def forward_message(
        self,
        message,
        thread_id: str | None = None,
        *,
        text: str | None = None,
        forward_thread_id: str | None = None,
    ) -> str:
        """Forward a received message into a thread.

        ``message`` may be a received model or a bare message id, so the
        existing ``forward_message(message_id, forward_thread_id)`` call form
        keeps working.  Ordinary threads ask the server to re-send the source
        message by id.  Encrypted threads have no forward-by-id operation, so
        the source text is re-sent with the forwarded marker; pass ``text=``
        when the model does not carry a text body.
        """
        target = thread_id if thread_id is not None else forward_thread_id
        if target is None:
            raise ValidationError("forward_message needs a destination thread id")
        message_id = getattr(message, "id", None) or getattr(message, "message_id", None)
        if not message_id and isinstance(message, str):
            message_id = message
        if not message_id:
            raise ValidationError("forward source has no message id")
        thread = await self._routed_thread(target)
        self._reject_encrypted_downgrade(str(target), thread)
        if thread.folder is ThreadFolder.E2EE:
            body = text
            if body is None:
                body = getattr(message, "body", None)
            if not isinstance(body, str) or not body:
                raise MessageSendError(
                    "Encrypted forwarding needs the source text; pass text=..."
                )
            peer = await self._encrypted_peer(str(target), thread)
            session = await self._ensure_e2ee_session()
            from ..e2ee.send import E2EESendError, SendRejectedError

            try:
                result = await session.send_text(peer, body, forwarded=True)
            except SendRejectedError as exc:
                raise MessageSendError(f"The server rejected the forward: {exc}") from exc
            except E2EESendError as exc:
                raise MessageNotSentError(str(exc)) from exc
            return self._accepted(result)

        await self._ensure_ordinary_transport()
        return await self._send_message_ordinary(
            None,
            str(target),
            forward_message_id=str(message_id),
            _require_ack=True,
        )

    async def send_media(
        self,
        thread_id: str,
        media_type: AttachmentType,
        source,
        *,
        caption=None,
        **options,
    ) -> str:
        """Send one media item to an ordinary or encrypted thread.

        ``media_type`` is an :class:`~fbchat_muqit.models.attachment.AttachmentType`:
        ``IMAGE``, ``VIDEO``, ``GIF``, ``AUDIO``, ``FILE``, ``STICKER``,
        ``CONTACT`` (inline vCard), ``LOCATION`` (inline coordinates),
        ``CONTACT_SHARE`` (Messenger XMA contact card) and ``LOCATION_SHARE``
        (pinned-location XMA card).  Ordinary threads support the uploaded
        media kinds through the ordinary upload path; contact and location
        kinds are encrypted-only.  For a contact card prefer
        :meth:`send_contact`.  Legacy kind strings are accepted for
        compatibility.

        On an encrypted thread, an image/video ``caption`` is sent as one
        paired action: a caption text message followed by the media message,
        linked with Meta's ``media_caption_association``/media-group metadata so
        clients render them as one media+caption message.  Messenger web ignores
        the protobuf caption field on media messages.
        """
        from ..e2ee.attachments import coerce_attachment_type

        try:
            attachment_type = coerce_attachment_type(media_type)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        if isinstance(media_type, str) and media_type.strip().lower().replace("-", "_") in (
            "voice",
            "ptt",
        ):
            options.setdefault("ptt", True)
        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is ThreadFolder.E2EE:
            peer = await self._encrypted_peer(str(thread_id), thread)
            session = await self._ensure_e2ee_session()
            if caption is not None:
                if attachment_type not in (
                    AttachmentType.IMAGE,
                    AttachmentType.VIDEO,
                    AttachmentType.GIF,
                ):
                    raise ValidationError(
                        f"{attachment_type.name} media does not take a caption"
                    )
                options["caption"] = caption
            from ..e2ee.send import E2EESendError, SendRejectedError

            try:
                result = await session.send_media(
                    attachment_type, peer, source, **options
                )
            except SendRejectedError as exc:
                raise MessageSendError(f"The server rejected the media: {exc}") from exc
            except E2EESendError as exc:
                raise MessageNotSentError(str(exc)) from exc
            return self._accepted(result)

        await self._ensure_ordinary_transport()
        if attachment_type is AttachmentType.STICKER:
            return await self._send_message_ordinary(
                None, str(thread_id), sticker=str(source), _require_ack=True
            )
        if attachment_type not in (
            AttachmentType.IMAGE,
            AttachmentType.VIDEO,
            AttachmentType.GIF,
            AttachmentType.AUDIO,
            AttachmentType.FILE,
        ):
            raise MessageSendError(
                f"{attachment_type.name} media is only supported on encrypted threads"
            )
        if not isinstance(source, (str, Path)):
            raise ValidationError(
                "ordinary media sends require a local file path or an http(s) URL; "
                "raw bytes are only supported on encrypted threads"
            )
        source_text = str(source)
        if source_text.startswith(("http://", "https://")):
            return await self._send_message_ordinary(
                caption,
                str(thread_id),
                file_url=[source_text],
                _require_ack=True,
            )
        return await self._send_message_ordinary(
            caption,
            str(thread_id),
            file_path=[source_text],
            _require_ack=True,
        )

    async def send_image(self, thread_id: str, source, *, caption=None, **options) -> str:
        """Send an image to an ordinary or encrypted thread.

        ``source`` is a local path or http(s) URL on ordinary threads; encrypted
        threads also accept raw bytes, a file-like object or a public URL.
        ``caption`` is paired with the image on encrypted threads. Returns the
        accepted message id.
        """
        return await self.send_media(
            thread_id, AttachmentType.IMAGE, source, caption=caption, **options
        )

    async def send_video(self, thread_id: str, source, *, caption=None, **options) -> str:
        """Send a video; accepts the same sources and caption rules as
        :meth:`send_image`."""
        return await self.send_media(
            thread_id, AttachmentType.VIDEO, source, caption=caption, **options
        )

    async def send_gif(self, thread_id: str, source, *, caption=None, **options) -> str:
        """Send a GIF; accepts the same sources and caption rules as
        :meth:`send_image`."""
        return await self.send_media(
            thread_id, AttachmentType.GIF, source, caption=caption, **options
        )

    async def send_audio(self, thread_id: str, source, **options) -> str:
        """Send an audio file; accepts local/URL sources on ordinary threads
        and bytes, file-like objects or URLs on encrypted threads."""
        return await self.send_media(thread_id, AttachmentType.AUDIO, source, **options)

    async def send_document(self, thread_id: str, source, **options) -> str:
        """Send a document/file; accepts local/URL sources on ordinary threads
        and bytes, file-like objects or URLs on encrypted threads."""
        return await self.send_media(thread_id, AttachmentType.FILE, source, **options)

    async def send_sticker(self, thread_id: str, source, **options) -> str:
        """Send a sticker. Ordinary threads require a server sticker id;
        encrypted threads require local bytes, a path, a file-like object or a
        URL."""
        return await self.send_media(thread_id, AttachmentType.STICKER, source, **options)

    @staticmethod
    def _attachment_url(message) -> Optional[str]:
        for attachment in getattr(message, "attachments", None) or ():
            for name in ("playable_url", "download_url", "url"):
                value = getattr(attachment, name, None)
                if isinstance(value, str) and value:
                    return value
            for name in ("preview", "large_preview", "thumbnail"):
                image = getattr(attachment, name, None)
                value = getattr(image, "url", None)
                if isinstance(value, str) and value:
                    return value
        return None

    async def download_media(self, message, destination=None, *, media_type=None):
        """Download the media a message describes, and never automatically.

        Encrypted messages go through the encrypted media service.  Ordinary
        messages download from the attachment URL.  Returns bytes, or the
        written :class:`~pathlib.Path` when ``destination`` is given.
        ``media_type`` optionally overrides the encrypted attachment type
        (for example ``MediaType.IMAGE``) when it cannot be inferred.
        """
        if getattr(message, "is_e2ee", False):
            session = self._active_e2ee_session()
            if session is None:
                session = await self._ensure_e2ee_session()
            if media_type is None:
                data = await session.download_media(message)
            else:
                data = await session.download_media(message, media_type=media_type)
            if destination is not None:
                path = Path(destination).expanduser()
                path.write_bytes(data)
                return path
            return data

        url = self._attachment_url(message)
        if url is None:
            raise AttachmentError("message has no downloadable attachment")
        if destination is not None:
            path = Path(destination)
            await self.download(url, str(path))
            return path
        if self._client._state is None:
            await self._client.start()
        assert self._client._state is not None
        async with self._client._state._download_session.get(url) as response:
            response.raise_for_status()
            return await response.read()

    async def react(self, reaction: str, message_id: str, thread_id: str, *, from_me=None):
        """React to a message on either transport.

        Pass ``reaction=""`` to remove the existing reaction.  Encrypted
        reactions and removals must identify the target author: pass
        ``from_me=True`` or ``False``.

        Returns:
            ActionResult: Whether the server accepted the reaction.
        """
        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is ThreadFolder.E2EE:
            if from_me is None:
                raise ValidationError(
                    "Encrypted reactions need from_me=True/False to identify "
                    "the target message's author"
                )
            peer = await self._encrypted_peer(str(thread_id), thread)
            session = await self._ensure_e2ee_session()
            from ..e2ee.send import E2EESendError

            try:
                if reaction == "":
                    result = await session.unreact(
                        peer, message_id, from_me=from_me
                    )
                else:
                    result = await session.react(
                        peer, message_id, reaction, from_me=from_me
                    )
            except E2EESendError as exc:
                raise MessageSendError(str(exc)) from exc
            return self._action_outcome(result)
        await self._ensure_ordinary_transport()
        return await self._react_ordinary(reaction, message_id, str(thread_id))

    async def unsend(self, message_id: str, thread_id: str):
        """Unsend one of our messages for everyone, on either transport.

        Returns:
            ActionResult: Whether the server accepted the request.
        """
        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is ThreadFolder.E2EE:
            peer = await self._encrypted_peer(str(thread_id), thread)
            session = await self._ensure_e2ee_session()
            from ..e2ee.send import E2EESendError

            try:
                result = await session.unsend(peer, message_id)
            except E2EESendError as exc:
                raise MessageSendError(str(exc)) from exc
            return self._action_outcome(result)
        await self._ensure_ordinary_transport()
        return await self._unsend_ordinary(message_id, str(thread_id))

    async def edit_message(self, thread_id: str, message_id: str, new_text: str):
        """Edit one of our messages.  Only encrypted threads support this today.

        Returns:
            ActionResult: Whether the server accepted the edit.
        """
        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is not ThreadFolder.E2EE:
            raise MessageSendError(
                "Editing an ordinary Messenger message is not implemented"
            )
        peer = await self._encrypted_peer(str(thread_id), thread)
        session = await self._ensure_e2ee_session()
        from ..e2ee.send import E2EESendError

        try:
            result = await session.edit_message(peer, message_id, new_text)
        except E2EESendError as exc:
            raise MessageSendError(str(exc)) from exc
        return self._action_outcome(result)

    async def typing(
        self,
        thread_id: str,
        state=None,
        thread_type: ThreadType = ThreadType.GROUP,
        *,
        is_typing: bool | None = None,
    ):
        """Send a chat-state signal on either transport.

        Pass a :class:`~fbchat_muqit.models.enums.ChatState` value
        (``TYPING``, ``IDLE`` or encrypted-only ``RECORDING_AUDIO``), or the
        legacy boolean form (``True`` = ``TYPING``, ``False`` = ``IDLE``).
        ``TypingState.STARTED`` also maps to ``TYPING`` and
        ``PAUSED``/``STOPPED`` to ``IDLE``.

        Encrypted typing works in both directions; the session announces
        availability first, which the server requires before it will deliver
        chatstate.  Incoming typing arrives as ``EventType.TYPING`` with a
        canonical ``Typing`` event whose ``is_e2ee`` is true.
        """
        from ..models.enums import ChatState, TypingState
        from ..exception.errors import ValidationError

        if is_typing is not None:
            if state is not None:
                raise ValidationError("pass either state or is_typing, not both")
            state = is_typing
        if state is None:
            raise ValidationError("typing requires a ChatState or is_typing bool")
        if isinstance(state, ChatState):
            chat_state = state
        elif isinstance(state, bool):
            chat_state = ChatState.TYPING if state else ChatState.IDLE
        elif isinstance(state, TypingState):
            chat_state = (
                ChatState.TYPING
                if state is TypingState.STARTED
                else ChatState.IDLE
            )
        elif isinstance(state, str):
            try:
                chat_state = ChatState(state.strip().lower())
            except ValueError as exc:
                raise ValidationError(
                    "state must be a ChatState, TypingState or bool"
                ) from exc
        else:
            raise ValidationError("state must be a ChatState, TypingState or bool")

        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is ThreadFolder.E2EE:
            peer = await self._encrypted_peer(str(thread_id), thread)
            session = await self._ensure_e2ee_session()
            await session.send_chatstate(peer, chat_state)
            return None
        if chat_state is ChatState.RECORDING_AUDIO:
            raise MessageSendError(
                "recording_audio chatstate is only supported on encrypted threads"
            )
        await self._ensure_ordinary_transport()
        return await self._typing_ordinary(
            str(thread_id), chat_state is ChatState.TYPING, thread_type
        )

    async def mark_as_read(self, thread_id: str):
        """Mark an ordinary thread read.  Encrypted threads need message ids."""
        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is ThreadFolder.E2EE:
            raise ThreadError(
                "Encrypted read receipts name message ids; "
                "use mark_read(thread_id, message_ids)"
            )
        await self._ensure_ordinary_transport()
        return await self._mark_as_read_ordinary(str(thread_id))

    async def mark_read(self, thread_id: str, message_ids, *, read_self: bool = False):
        """Mark messages read on either transport.

        Encrypted threads use the supplied ids.  Ordinary threads only have a
        thread-level watermark, so the ids are not used there.
        """
        thread = await self._routed_thread(thread_id)
        self._reject_encrypted_downgrade(thread_id, thread)
        if thread.folder is ThreadFolder.E2EE:
            peer = await self._encrypted_peer(str(thread_id), thread)
            session = await self._ensure_e2ee_session()
            return await session.mark_read(peer, message_ids, read_self=read_self)
        return await self._mark_as_read_ordinary(str(thread_id))

    async def download(self, url: str, filename: str):
        """Download a Messenger attachment from its URL."""
        if self._client._state:
            await self._client._state.download_file(url, filename)

    def _should_start_e2ee(self) -> bool:
        if self._e2ee_enabled is not None:
            return self._e2ee_enabled
        if self._e2ee_config is not None:
            return True
        from ..e2ee.session import default_store_path

        return default_store_path(str(self._client._uid), create=False).is_file()

    async def _notify_peers(self):
        """Recent one-to-one users to notify when a new device registers.

        Mirrors the Messenger client's ``loadRecentParticipants``: recent
        non-group threads, interpreted as user ids, excluding this account and
        capped at the notify limit.  Encrypted and ordinary threads are separate
        folders, so both are read.
        """
        from ..e2ee.device_sync import MAX_NOTIFY_USERS
        from ..e2ee.transport.node import JID

        threads = []
        for folder in (ThreadFolder.INBOX, ThreadFolder.E2EE):
            try:
                threads.extend(await self.fetch_thread_list(
                    limit=MAX_NOTIFY_USERS * 4,
                    thread_folder=folder,
                ))
            except Exception as exc:  # noqa: BLE001 - notification is best effort
                self.logger.warning(
                    "Could not list %s threads for device notification: %s",
                    folder.value, exc,
                )

        # An E2EE one-to-one thread may be listed by its synthetic Facebook
        # thread key; the WhatsApp JID (the peer's user id) is the real target.
        reverse = {}
        if any(thread.folder is ThreadFolder.E2EE for thread in threads):
            mapping = await self._thread_key_map()
            reverse = {str(fb_key): str(wa_jid) for wa_jid, fb_key in mapping.items()}

        own_id = str(self._client._uid)
        seen: set[str] = set()
        peers: list[JID] = []
        for thread in threads:
            if thread.thread_type is not ThreadType.USER:
                continue
            raw_id = str(thread.thread_id)
            user_id = reverse.get(raw_id, raw_id)
            if not user_id.isdigit() or user_id == own_id or user_id in seen:
                continue
            seen.add(user_id)
            peers.append(JID(user_id, "msgr"))
            if len(peers) >= MAX_NOTIFY_USERS:
                break
        return tuple(peers)

    async def _publish_e2ee_event(self, event_type: EventType, *args) -> None:
        self._client._enqueue_events([ParsedEvent(event_type, args)])

    def _remember_e2ee_session(self, session: E2EESession) -> None:
        closing = self._client._shutdown_task and not self._client._shutdown_task.done()
        if self._client._state is None or closing:
            raise RealtimeError("Client is closing; cannot attach an encrypted session")
        self._e2ee_sessions.add(session)

    def _forget_e2ee_session(self, session: E2EESession) -> None:
        self._e2ee_sessions.discard(session)

    async def _start_e2ee(self, *, reconnect: bool = False) -> E2EESession:
        from ..e2ee.session import E2EESession, E2EESessionConfig

        if self._managed_e2ee is not None:
            return self._managed_e2ee
        if self._e2ee_enabled is False:
            raise RealtimeError("Encrypted messaging is disabled for this client")
        if self._e2ee_config is not None:
            config = self._e2ee_config
        elif self._e2ee_enabled is True:
            # Explicit enablement is the enrollment opt-in: a first run with no
            # device registers one.  Auto-detection (a store already on disk)
            # and every reconnect stay non-registering.
            config = E2EESessionConfig(allow_registration=True)
        else:
            config = E2EESessionConfig(allow_registration=False)
        if reconnect:
            config = replace(config, allow_registration=False)
        async with self._e2ee_lock:
            if self._managed_e2ee is not None:
                return self._managed_e2ee
            session = await E2EESession.connect(
                self,
                config=config,
                event_sink=self._publish_e2ee_event,
                peers=self._notify_peers,
            )
            self._managed_e2ee = session
            return session

    async def _supervise_e2ee(self) -> None:
        while self._client._listening and self._managed_e2ee is not None:
            session = self._managed_e2ee
            try:
                failure = await session.wait_closed()
            except Exception as exc:
                failure = exc
            if not self._client._listening or self._managed_e2ee is not session:
                return
            self._managed_e2ee = None
            await session.close()
            for delay in (1, 2, 4):
                await asyncio.sleep(delay)
                if not self._client._listening:
                    return
                try:
                    await self._start_e2ee(reconnect=True)
                except Exception as exc:
                    failure = exc
                    continue
                if not self._client._listening:
                    # A stop raced the reconnect; do not leak the new session.
                    replaced, self._managed_e2ee = self._managed_e2ee, None
                    if replaced is not None:
                        await replaced.close()
                    return
                break
            else:
                await self._client._terminal_failure("encrypted messaging", failure)
                return

    async def send_contact(
        self,
        text: str | None,
        contact_id: str | int,
        thread_id: str,
        *,
        display_name: str | None = None,
        preview=None,
        subtitle: str = "Facebook",
        **options,
    ) -> str | None:
        """Share a Messenger contact card in a thread.

        On an encrypted thread this sends Messenger's Armadillo XMA contact
        card (``contact_share``).  ``display_name`` is required there and
        ``preview`` may be image bytes or a local image path; ``text`` is
        carried as the card's message text.  On an ordinary thread it
        publishes the ``/ls_req`` contact-sharing task (label 359) and returns
        ``None`` after publishing.
        """
        thread = await self._public_thread_route(thread_id)
        if thread is not None:
            if thread.folder is ThreadFolder.E2EE:
                resolved_preview = None
                if not display_name or preview is None:
                    users = {}
                    try:
                        users = await self.fetch_user_info(str(contact_id))
                    except Exception as exc:  # noqa: BLE001 - surfaced below if needed
                        if not display_name:
                            raise ValidationError(
                                f"Could not resolve profile name for {contact_id}; "
                                "pass display_name=..."
                            ) from exc
                        self.logger.warning(
                            "Could not resolve contact profile %s: %s",
                            contact_id,
                            exc,
                        )
                    user = users.get(str(contact_id)) or next(
                        iter(users.values()), None
                    )
                    if not display_name and user is not None:
                        display_name = user.name or user.alternate_name or None
                    if preview is None and user is not None and user.image:
                        image_url = str(user.image)
                        state = self._client._state
                        if state is not None:
                            try:
                                files = await state.get_files_from_urls([image_url])
                                if files and files[0][1]:
                                    resolved_preview = bytes(files[0][1])
                            except Exception as exc:  # noqa: BLE001 - card still sends
                                self.logger.warning(
                                    "Could not fetch contact profile picture: %s", exc
                                )
                if not isinstance(display_name, str) or not display_name:
                    raise ValidationError(
                        "display_name is required for encrypted contact cards"
                    )
                peer = await self._encrypted_peer(str(thread_id), thread)
                session = await self._ensure_e2ee_session()
                preview_bytes = None
                if preview is not None:
                    if isinstance(preview, (bytes, bytearray, memoryview)):
                        preview_bytes = bytes(preview)
                    else:
                        from ..e2ee.media.source import read_media_source

                        preview_bytes = read_media_source(preview)
                elif resolved_preview is not None:
                    preview_bytes = resolved_preview
                from ..e2ee.send import E2EESendError, SendRejectedError

                try:
                    result = await session.send_media(
                        AttachmentType.CONTACT_SHARE,
                        peer,
                        preview_bytes,
                        profile_id=contact_id,
                        display_name=display_name,
                        subtitle=subtitle,
                        message_text=text or "",
                        **options,
                    )
                except SendRejectedError as exc:
                    raise MessageSendError(
                        f"The server rejected the contact card: {exc}"
                    ) from exc
                except E2EESendError as exc:
                    raise MessageNotSentError(str(exc)) from exc
                except (TypeError, ValueError) as exc:
                    raise ValidationError(str(exc)) from exc
                return self._accepted(result)
            await self._ensure_ordinary_transport()

        payload = {
            "app_id": "2220391788200892",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "failure_count": None,
                        "label": "359",
                        "payload": json.dumps({
                            "contact_id": str(contact_id),
                            "sync_group": 1,
                            "text": text,
                            "thread_id": thread_id,
                        }),
                        "queue_name": "messenger_contact_sharing",
                        "task_id": self._get_task_id(),
                    }
                ],
                "version_id": "7214102258676893",
            }),
            "request_id": self._get_request_id(),
            "type": 3,
        }
        if self._mqtt is None:
            raise FBChatError(
                "Messenger transport is not connected; call start_listening() "
                "or connect() before sharing a contact"
            )
        await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)
        return None

    async def _public_thread_route(self, thread_id: str):
        thread = await self._routed_thread(str(thread_id))
        self._reject_encrypted_downgrade(str(thread_id), thread)
        return thread

    async def send_link_share(
        self,
        url: str,
        thread_id: str,
        *,
        title: Optional[str] = None,
        description: Optional[str] = None,
        identifier: Optional[str] = None,
        is_facebook: bool = False,
        reply_to_message=None,
        reply_to_sender=None,
        reply_to=None,
    ) -> str | None:
        """Send a URL preview card, choosing the transport automatically.

        On an encrypted thread this sends Messenger's Armadillo XMA link-share
        card with the supplied metadata.  On an ordinary thread it sends the
        URL as a normal text message so Messenger generates its own preview.

        ``reply_to_message`` accepts a received message object or message id;
        encrypted replies that name only an id also need ``reply_to_sender``.
        ``reply_to`` is accepted as an alias for ``reply_to_message``.
        Returns the accepted message id on an encrypted thread.
        """
        # Accept either (url, thread_id) — matching send_message — or the
        # legacy session order (thread_id, url) when the arguments are clearly
        # reversed.
        if (
            isinstance(url, (str, int))
            and str(url).isdigit()
            and isinstance(thread_id, str)
            and thread_id.startswith(("http://", "https://"))
        ):
            url, thread_id = thread_id, str(url)
        if reply_to is not None:
            if reply_to_message is not None:
                raise ValidationError("pass either reply_to or reply_to_message, not both")
            reply_to_message = reply_to
        thread = await self._public_thread_route(thread_id)
        reply_target, reply_sender = self._reply_target(
            reply_to_message, reply_to_sender
        )
        if thread.folder is ThreadFolder.E2EE:
            if isinstance(reply_target, str) and not reply_sender:
                raise ValidationError(
                    "Replying by message id on an encrypted thread requires "
                    "reply_to_sender=<author id>"
                )
            peer = await self._encrypted_peer(str(thread_id), thread)
            session = await self._ensure_e2ee_session()
            from ..e2ee.send import E2EESendError, SendRejectedError

            try:
                result = await session.send_link_share(
                    peer,
                    url,
                    title=title,
                    description=description,
                    identifier=identifier,
                    is_facebook=is_facebook,
                    reply_to=reply_target,
                    reply_to_sender=reply_sender,
                )
            except SendRejectedError as exc:
                raise MessageSendError(
                    f"The server rejected the link share: {exc}"
                ) from exc
            except E2EESendError as exc:
                raise MessageNotSentError(str(exc)) from exc
            except (TypeError, ValueError) as exc:
                raise ValidationError(str(exc)) from exc
            return self._accepted(result)

        await self._ensure_ordinary_transport()
        reply_id = reply_target
        if reply_id is not None and not isinstance(reply_id, str):
            reply_id = getattr(reply_id, "message_id", None) or getattr(
                reply_id, "id", None
            )
        return await self._send_message_ordinary(
            url,
            str(thread_id),
            reply_to_message=reply_id,
            _require_ack=True,
        )

    async def send_media_group(
        self,
        thread_id: str,
        items,
        *,
        caption: Optional[str] = None,
        mentions=None,
        reply_to_message=None,
        reply_to_sender=None,
        reply_to=None,
    ) -> str | None:
        """Send grouped media as one encrypted action.

        ``items`` is a sequence of ``(media_type, source, options)`` entries in
        the same form as ``E2EESession.send_media_group``, where ``media_type``
        is an :class:`~fbchat_muqit.models.attachment.AttachmentType`.
        ``source`` may be bytes, a local path, a file-like object or a public
        URL depending on the media helper.  A caption is sent as the paired
        caption message and all media share the media-group metadata.  Ordinary
        senders should use :meth:`send_message` with multiple
        ``file_path``/``file_url`` entries.
        """
        if reply_to is not None:
            if reply_to_message is not None:
                raise ValidationError("pass either reply_to or reply_to_message, not both")
            reply_to_message = reply_to
        thread = await self._public_thread_route(thread_id)
        if thread.folder is not ThreadFolder.E2EE:
            raise MessageSendError(
                "Grouped media metadata is only implemented for encrypted threads; "
                "use send_message with file_path/file_url for ordinary threads"
            )
        reply_target, reply_sender = self._reply_target(
            reply_to_message, reply_to_sender
        )
        if isinstance(reply_target, str) and not reply_sender:
            raise ValidationError(
                "Replying by message id on an encrypted thread requires "
                "reply_to_sender=<author id>"
            )
        triples = None
        if mentions:
            triples = tuple(
                (m.user_id, m.offset, m.length) if isinstance(m, Mention) else m
                for m in mentions
            )
        peer = await self._encrypted_peer(str(thread_id), thread)
        session = await self._ensure_e2ee_session()
        from ..e2ee.send import E2EESendError, SendRejectedError

        try:
            result = await session.send_media_group(
                peer,
                items,
                caption=caption,
                mentions=triples,
                reply_to=reply_target,
                reply_to_sender=reply_sender,
            )
        except SendRejectedError as exc:
            raise MessageSendError(
                f"The server rejected the media group: {exc}"
            ) from exc
        except E2EESendError as exc:
            raise MessageNotSentError(str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise ValidationError(str(exc)) from exc
        return self._accepted(result)

    async def unreact(
        self,
        message_id: str,
        thread_id: str,
        *,
        from_me: bool | None = None,
    ) -> ActionResult:
        """Remove a reaction from a message, choosing the transport.

        Ordinary threads use the empty-reaction task.  Encrypted removals need
        ``from_me=True`` or ``False`` to identify the target message's author.
        """
        thread = await self._public_thread_route(thread_id)
        if thread.folder is ThreadFolder.E2EE:
            if from_me is None:
                raise ValidationError(
                    "Encrypted reaction removals need from_me=True/False to "
                    "identify the target message's author"
                )
            peer = await self._encrypted_peer(str(thread_id), thread)
            session = await self._ensure_e2ee_session()
            from ..e2ee.send import E2EESendError

            try:
                result = await session.unreact(
                    peer, message_id, from_me=from_me
                )
            except E2EESendError as exc:
                raise MessageSendError(str(exc)) from exc
            return self._action_outcome(result)
        await self._ensure_ordinary_transport()
        return await self._react_ordinary("", message_id, str(thread_id))

    async def get_devices(self, user_id: str | int | None = None):
        """Return the encrypted session's cached device list for ``user_id``.

        Defaults to the logged-in account.  This starts the managed encrypted
        session if needed and returns the cached ``DeviceInfo`` entries from
        its store; it does not issue a device-discovery request.
        """
        session = self._active_e2ee_session()
        if session is None:
            session = await self._ensure_e2ee_session()
        if user_id is None:
            return await session.get_devices()
        return await session.get_devices(user_id)

    async def _forward_message_ordinary(self, message_id: str, forward_thread_id: str):
        """Forwards a message by Its Id.

        Args:
            message_id (str): The Id of the message you want to forward. 
            forward_thread_id (str): The Thread you want to forward the message to. 
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "failure_count": None,
                        "label": "46",  # From captured payload
                        "payload": json.dumps({
                            "thread_id": int(forward_thread_id),
                            "otid": generate_offline_threading_id(),
                            "source": 65537,
                            "send_type": 5,  # File send
                            "sync_group": 1,
                            "mark_thread_read": 0,
                            "forwarded_msg_id": message_id,
                            "strip_forwarded_msg_caption": 0,
                            "initiating_source": 1,
                            "text": None,
                        }),
                        "queue_name": str(forward_thread_id),
                        "task_id": self._get_task_id()
                    }
                ],
                "version_id": "24628521740133582"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }

        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)
    async def _unsend_ordinary(self, message_id: str, thread_id: str) -> ActionResult:
        """Unsent a message for everyone which is sent by the Client by its message id.

        Args:
            message_id (str): Id of the message you want to unsend.
            thread_id (str): The Id of the Thread where message was sent.

        Returns:
            ActionResult: Whether the server accepted the request.
        """
        form = {
          "app_id": "772021112871879",
          "payload": json.dumps({
            "epoch_id": int(generate_offline_threading_id()),
            "tasks": [
                {
                    "label": "33",
                    "payload": json.dumps({
                        "message_id": message_id,
                        "thread_key": int(thread_id),
                        "sync_group": 1
                        }),
            "queue_name": "unsend_message",
            "task_id": self._get_task_id()
            }
                ],
            "version_id": "24959613840289226"
        }),
        "request_id": self._get_request_id(),
        "type": 3
        }
        return await self._send_action(form)


    async def _react_ordinary(self, reaction: str, message_id: str, thread_id: str) -> ActionResult:
        """React to message using The message's id

        Args:
            reaction (str): The reaction emoji, or "" to remove the reaction.
            message_id (str): Id of the message to react.
            thread_id (str): Thread Id of the message.

        Returns:
            ActionResult: Whether the server accepted the request.
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                {
                    "failure_count": None,
                    "label": "29",
                    "payload": json.dumps({
                        "thread_key": int(thread_id),
                        "timestamp_ms": now(),
                        "message_id": message_id,
                        "actor_id": self._client._uid,
                        "reaction": reaction,
                        "reaction_style": None,
                        "sync_group": 1,
                        "send_attribution": 65537,
                        "dataclass_params": None,
                        "attachment_fbid": None
                        }),
                    "queue_name": json.dumps(["reaction", message_id]),
                    "task_id": self._get_task_id()
                }
                    ],
                "version_id": "25137701082502211"
                }),
            "request_id": self._get_request_id(),
            "type": 3
            }
        return await self._send_action(payload)



    async def search_message(self, text: str, thread_id: str, thread_type: ThreadType = ThreadType.GROUP)-> Dict:
        """Search for a specific text message in a Thread 

        Args:
            text (str): The text message to search. 
            thread_id (str): The Thread where you want to search the text. 
            thread_type (ThreadType): The type of the Thread.

        Returns:
            Dict: A Dict containing The text message matched search results. 
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": generate_offline_threading_id(),
                "tasks": [
                    {
                    "failure_count": None,
                    "label": "107",
                    "payload": json.dumps({
                        "query": text,  # the text to search
                        "type": thread_type.value,
                        "thread_key": int(thread_id), # id of the thread
                        "next_page_cursor": None
                        }),
                    "queue_name": "message_search",
                    "task_id": self._get_task_id() # gets incremented task id
                    }
                        ],
                "version_id": "24628521740133582"
                }),
            "request_id": self._get_request_id(), # gets incremented request id
            "type": 3
        }
        response = await self._send_request(payload=payload)
        return parse_message_search(response.payload)


    async def pin_message(
        self,
        thread_id: str,
        message_id: str,
        pin: bool = True,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """Pin or unpin a message in a thread.

        E2EE threads use the dedicated ``e2ee_pin_msg_*`` / ``e2ee_unpin_msg_*``
        tasks (labels ``1010`` / ``1011``), which address the thread by
        ``armadillo_thread_key`` and carry the message id as
        ``offline_threading_id``; the legacy label ``751`` is kept for ordinary
        threads.

        Args:
            thread_id (str): The Thread where to pin the message.
            message_id (str): The message to pin: either the ``mid.$…`` id
                returned by ``fetch_thread_messages`` or the numeric offline
                threading id.  E2EE pins require the latter, so it is looked up
                automatically when needed.
            pin (bool): Pins the message the if True and unpins if the value is False.
            wait (bool): Return the server's verdict instead of only publishing.
            sync_group (int): Lightspeed sync group to use (default: detected).
        """
        key, group = await self._resolve_target_for(thread_id, sync_group)
        if group == SYNC_GROUP_E2EE:
            otid = await self.message_offline_threading_id(thread_id, message_id)
            timestamp = now()
            prefix = "e2ee_pin_msg" if pin else "e2ee_unpin_msg"
            return await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="1010" if pin else "1011",
                queue=f"{prefix}_{timestamp}",
                payload={
                    "armadillo_thread_key": key,
                    "offline_threading_id": otid,
                    "timestamp_ms": timestamp,
                    "sync_group": group,
                },
                sync_group=group,
                wait=wait,
            )
        return await self._publish_legacy_task(
            label="751",
            queue="set_pinned_message_search",
            payload={
                "thread_key": key,
                "message_id": message_id,
                "pinned_message_state": 1 if pin else 0,
            },
            sync_group=group,
            app_id="772021112871879",
            version_id="9507618899363250",
            wait=wait,
        )
    async def _mark_as_read_ordinary(self, thread_id: str):
        """Mark a Thread As Read. 

        Args:
            thread_id (str): The Thread Id of Thread to mark as read.
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "21",
                        "task_id": self._get_task_id(),
                        "payload": json.dumps({
                            "thread_id": int(thread_id),
                            "last_read_watermark_ts": now() + 5000,
                            "sync_group": 1
                            }),
                        "queue_name": thread_id
                    },
                ],
                "version_id": "24279165305039531"
                        }),
            "request_id": self._get_request_id(),
            "type": 3
         }
        
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)


    async def mark_as_unread(self, thread_id: str):
        """Mark an ordinary thread as unread.

        Args:
            thread_id (str): The thread id of the ordinary thread to mark unread.
        """
        payload = {
          "app_id": "772021112871879",
          "payload": json.dumps({
            "epoch_id": int(generate_offline_threading_id()),
            "tasks": [
              {
                "label": "49",
                "payload": json.dumps({
                  "thread_key": int(thread_id),
                  "last_read_watermark_timestamp_ms": now(),
                  "sync_group": 1
                    }),
                "queue_name": str(thread_id),
                "task_id": self._get_task_id()
                }
            ],
            "version_id": "24959613840289226"
        }),
        "request_id": self._get_request_id(),
        "type": 3
        }
        

        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)


    async def _typing_ordinary(
        self,
        thread_id: str,
        state=None,
        thread_type: ThreadType = ThreadType.GROUP,
        *,
        is_typing: bool | None = None,
    ):
        """Starts/Stops typing indicator.

        Args:
            thread_id (str): The Thread to show typing indicator.
            state: A :class:`~fbchat_muqit.models.enums.ChatState`
                (``TYPING`` or ``IDLE`` on the ordinary transport), or the
                legacy boolean form.
            thread_type (ThreadType): Type of the Thread.
            is_typing (bool): Legacy keyword alias for the boolean state.
        """
        if is_typing is not None:
            if state is not None:
                raise ValidationError("pass either state or is_typing, not both")
            state = is_typing
        if state is None:
            raise ValidationError("typing requires a ChatState or is_typing bool")
        if isinstance(state, ChatState):
            chat_state = state
        elif isinstance(state, bool):
            chat_state = ChatState.TYPING if state else ChatState.IDLE
        elif isinstance(state, TypingState):
            chat_state = (
                ChatState.TYPING
                if state is TypingState.STARTED
                else ChatState.IDLE
            )
        elif isinstance(state, str):
            try:
                chat_state = ChatState(state.strip().lower())
            except ValueError as exc:
                raise ValidationError(
                    "state must be a ChatState, TypingState or bool"
                ) from exc
        else:
            raise ValidationError("state must be a ChatState, TypingState or bool")
        if chat_state is ChatState.RECORDING_AUDIO:
            raise MessageSendError(
                "recording_audio chatstate is only supported on encrypted threads"
            )
        is_typing = chat_state is ChatState.TYPING
        payload = {
            "app_id": "2220391788200892",
            "payload": json.dumps({
                "label": "3",
                "payload": json.dumps({
                    "thread_key": int(thread_id),
                    "is_group_thread": 0 if thread_type == ThreadType.USER else 1,
                    "is_typing": 1 if is_typing else 0,
                    "attribution": 0,
                    "sync_group": 1,
                    "thread_type": thread_type.value
                    }),
                "version": "5849951561777440"
                }),
            "request_id": self._get_request_id(),
            "type": 4
            }

        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def create_group_thread(self, participant_ids: List[str], emoji_sticker: str = "369239263222822")-> Optional[str]:
        """Creates a mssengsr Group Chat. 

        Args: 
            participant_ids (List[str]): A list of User Ids to create the group with them. 
            emoji (str): Any emoji is sent to finalise the group creation. 

        Returns:
            Optional[str]: If the group creation is succesfull then it returns the new created Thread's Id. 
        """
        client_thread_key = generate_offline_threading_id()
        # two payloas will be sent 
        payloads = [
                ("153",  json.dumps({
                            "participants": participant_ids,
                            "client_thread_key": generate_offline_threading_id(),
                            "sync_group": 1
                                }) ),
                ("130",  json.dumps({
                        "participants": participant_ids,
                        "send_payload": {
                            "thread_id": client_thread_key,
                            "otid": str(generate_offline_threading_id()),
                            "source": 65537,
                            "send_type": 2,
                            "sync_group": 1,
                            "mark_thread_read": 0,
                            "sticker_id": emoji_sticker,
                            "hot_emoji_size": 1,
                            "initiating_source": 1,
                            "skip_url_preview_gen": 0,
                            "text_has_links": 0,
                            "multitab_env": 0, },
                        "thread_metadata": None
                        }) )
                ]
        
        for label, p in payloads:
            payload = {
                "app_id": "772021112871879",
                "payload": json.dumps({
                    "epoch_id": int(generate_offline_threading_id()),
                    "tasks": [ 
                        {
                            "failure_count": None,
                            "label": label,
                            "payload": p,
                            "queue_name": str(client_thread_key),
                            "task_id": self._get_task_id()
                        }
                    ],
                    "version_id": "25137701082502211"
                }),
                "request_id": self._get_request_id(),
                "type": 3
                }

            if self._mqtt and label == "153":
                await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)
                continue

            result = await self._send_request(payload)
            new_thread_id = extract_thread_id_raw(result.payload)
            return new_thread_id

    async def provision_e2ee_thread(
        self,
        user_id: str | int,
        *,
        app_id: str = "772021112871879",
        version_id: str = "25137701082502211",
    ) -> E2EEThreadProvisioned:
        """Provision an encrypted one-to-one thread with ``user_id`` (manual).

        Nothing in the client calls this automatically.  Call it yourself when
        you need to start an encrypted thread with a user who does not have one
        yet.  The Messenger transport must be connected (``connect()`` or
        ``start_listening()``) because the request uses ``/ls_req``.

        Submits task 388 (``CreateWhatsAppThreadTask``) for the user's numeric
        Messenger id, then submits any ``issueNewTask`` follow-ups the server
        returns (task 209 carries the real thread-create payload).  On success
        the cached routing state is cleared, so the next
        ``resolve_thread``/``send_message`` sees the new thread.

        Returns:
            E2EEThreadProvisioned: The generated offline thread key (used as
            the task queue) and the number of requests made.
        """
        if isinstance(user_id, bool):
            raise ValidationError("user_id must be a numeric Messenger user id")
        try:
            wa_jid = int(user_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                "user_id must be a numeric Messenger user id"
            ) from exc
        if wa_jid <= 0:
            raise ValidationError("user_id must be a positive numeric Messenger user id")

        offline_thread_key = int(generate_offline_threading_id())

        def build_request(label: str, queue_name: str, task_payload: str) -> dict:
            return {
                "app_id": app_id,
                "payload": json.dumps({
                    "epoch_id": int(generate_offline_threading_id()),
                    "tasks": [{
                        "failure_count": None,
                        "label": label,
                        "payload": task_payload,
                        "queue_name": queue_name,
                        "task_id": self._get_task_id(),
                    }],
                    "data_trace_id": None,
                    "version_id": version_id,
                }, separators=(",", ":")),
                "request_id": self._get_request_id(),
                "type": 3,
            }

        initial = build_request(
            "388",
            str(offline_thread_key),
            json.dumps({
                "wa_jid": wa_jid,
                "offline_thread_key": offline_thread_key,
                "thread_type": 15,
                "folder_type": 0,
                "bump_timestamp_ms": now(),
                "tam_thread_subtype": 0,
            }, separators=(",", ":")),
        )
        response = await self._send_request(initial)
        try:
            parsed = parse_e2ee_thread_response(response.payload)
        except ValueError as exc:
            raise FBChatError(
                "Malformed E2EE thread provisioning response",
                original_exception=exc,
            ) from exc
        if parsed.error:
            raise FBChatError(f"E2EE thread provisioning failed: {parsed.error}")

        requests = 1
        for follow_up in parsed.follow_up_tasks:
            follow = build_request(
                str(follow_up.context),
                follow_up.queue_name,
                follow_up.task_value,
            )
            result = await self._send_request(follow)
            try:
                checked = parse_e2ee_thread_response(result.payload)
            except ValueError as exc:
                raise FBChatError(
                    "Malformed E2EE thread provisioning follow-up response",
                    original_exception=exc,
                ) from exc
            if checked.error:
                raise FBChatError(
                    f"E2EE thread provisioning follow-up failed: {checked.error}"
                )
            requests += 1
        # The new hybrid mapping was read at most once per client; drop it so
        # the next classification does not reuse the pre-provisioning state.
        self._invalidate_thread_caches()
        self._thread_keys = None
        for cache_name in ("_thread_targets", "_sync_groups", "_routing_cache"):
            cache = getattr(self, cache_name, None)
            if isinstance(cache, dict):
                cache.clear()
        return E2EEThreadProvisioned(
            offline_thread_key=offline_thread_key,
            request_count=requests,
        )

    async def change_thread_approval(self, thread_id: str, enabled: bool):
        """Toggle (on/off) group join approval mode.
        
        Args:
            thread_id (str): The Thread to perform the action.
            enabled (bool): Enables join approval mode if True else disables.
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "28",  # from captured payload
                        "payload": json.dumps({
                            "thread_key": int(thread_id),
                            "enabled": 1 if enabled else 0,
                            "sync_group": 1
                        }),
                        "queue_name": "set_needs_admin_approval_for_new_participant",
                        "task_id": self._get_task_id(),
                        "failure_count": None
                    }
                ],
                "version_id": "31712138825101068"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def change_thread_message_share(
        self,
        thread_id: str,
        enabled: bool,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """Toggle (on/off) message sharing persmission of a Thread.

        Args:
            thread_id (str): The Id of the Thread to perform the action.
            enabled (bool): Enables message sharing persmission of a Thread if Value is True else disables if the value is False.
            wait (bool): Return the server's verdict instead of only publishing.
            sync_group (int): Lightspeed sync group to use (default: detected).
        """
        key, group = await self._resolve_target_for(thread_id, sync_group)
        payload = {
            "thread_key": key,
            "is_limit_sharing_enabled": 1 if enabled else 0,
            "sync_group": group,
            "offline_threading_id": None,
        }
        if group == SYNC_GROUP_E2EE:
            return await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="210002",
                queue="limit_sharing_setting",
                payload=payload,
                sync_group=group,
                wait=wait,
            )
        return await self._publish_legacy_task(
            label="210002",
            queue="limit_sharing_setting",
            payload=payload,
            sync_group=group,
            app_id="772021112871879",
            version_id="31712138825101068",
            wait=wait,
        )

    async def change_read_receipts(
        self,
        thread_id: str,
        enabled: bool,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """Enable or disable read receipts for a group thread.

        The wire field is ``is_read_receipts_disabled``, so ``enabled=True``
        sends ``0`` and ``enabled=False`` sends ``1``.  (An earlier version of
        this method sent the inverted flag.)

        Args:
            thread_id (str): The Id of the Thread to perform the action.
            enabled (bool): Enables if value is True else disables read receipts.
            wait (bool): Return the server's verdict instead of only publishing.
            sync_group (int): Lightspeed sync group to use (default: detected).
        """
        key, group = await self._resolve_target_for(thread_id, sync_group)
        payload = {
            "thread_key": key,
            "is_read_receipts_disabled": 0 if enabled else 1,
            "sync_group": group,
            "offline_threading_id": None,
        }
        if group == SYNC_GROUP_E2EE:
            return await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="60003",
                queue=str(key),
                payload=payload,
                sync_group=group,
                wait=wait,
            )
        return await self._publish_legacy_task(
            label="60003",
            queue=str(key),
            payload=payload,
            sync_group=group,
            app_id="772021112871879",
            version_id="31712138825101068",
            wait=wait,
        )

    async def add_participants(self, thread_id: str, user_ids: List[int]):
        """Add users to a messenger group. Only Group admin can perform this action.

        Args:
            thread_id (str): The Thread Id to add participants. 
            user_ids (List[str]): A list of User Ids to add the users to the Group. 
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "23",
                        "payload": json.dumps({
                            "thread_key": int(thread_id),
                            "contact_ids": user_ids,
                            "sync_group": 1
                        }),
                        "queue_name": str(thread_id),
                        "task_id": self._get_task_id(),
                        "failure_count": None
                    }
                ],
                "version_id": "31712138825101068"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def remove_participant(self, thread_id: str, user_id: str):
        """Remove a participant from a group. Only Group admin can perform this action.

        Args:
            thread_id (str): From the Thread to remove a participant. 
            user_id (str): The participant's User Id. 
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "140",
                        "payload": json.dumps({
                            "thread_id": int(thread_id),
                            "contact_id": int(user_id),
                            "sync_group": 1
                        }),
                        "queue_name": "remove_participant_v2",
                        "task_id": self._get_task_id(),
                        "failure_count": None
                    }
                ],
                "version_id": "31712138825101068"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def set_thread_admin(self, thread_id: str, user_id: str, is_admin: bool):
        """Grant or revoke admin privilege in a group. Only Group admin can perform this action.

        Args:
            thread_id (str): Thread where the action will be performed.
            user_id (str): The user's Id to Grant/revoke the user 's admin privilege.
            is_admin (bool): Grants The User admin privilege if True else revokes The User's admin privilege.
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "25",
                        "payload": json.dumps({
                            "thread_key": int(thread_id),
                            "contact_id": int(user_id),
                            "is_admin": 1 if is_admin else 0,
                            "sync_group": 1
                        }),
                        "queue_name": "admin_status",
                        "task_id": self._get_task_id(),
                        "failure_count": None
                    }
                ],
                "version_id": "31712138825101068"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def change_thread_image(self, thread_id: str, image_id: Optional[int] = None, image_path: Optional[str] = None, image_url: Optional[str] = None):
        """Change a Group's group photo.

        Args:
            thread_id (str): The  Thread's Which group photo will be changed.
            image_id (str): If a uploaded image's Id is available you can use that. 
            image_path (str): change group photo from your local image file.
            image_url (str): Use remote photo url to change group photo.
        """
        if image_path:
            image_da = await self.uploadFiles(file_path=[image_path])
            image_id = image_da[0]
        elif image_url:
            image_da = await self.uploadFiles(file_url=[image_url])
            image_id = image_da[0]
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "37",
                        "payload": json.dumps({
                            "thread_key": int(thread_id),
                            "image_id": image_id,
                            "sync_group": 1
                        }),
                        "queue_name": "thread_image",
                        "task_id": self._get_task_id(),
                        "failure_count": None
                    }
                ],
                "version_id": "25137701082502211"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def change_thread_name(self, thread_id: str, name: str):
        """Rename a group chat.
        
        Args: 
            thread_id (str): The Thread to perform the action. 
            name (str): The name to change to. 
        """
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "32",
                        "payload": json.dumps({
                            "thread_key": int(thread_id),
                            "thread_name": name,
                            "sync_group": 1
                        }),
                        "queue_name": str(thread_id),
                        "task_id": self._get_task_id(),
                        "failure_count": None
                    }
                ],
                "version_id": "25137701082502211"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

    async def change_thread_theme(
        self,
        thread_id: str,
        theme_id: int,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """Update a Thread's theme using theme Id. You can get available themeids using the ``fetch_thread_themes()`` method.

        E2EE threads are updated over the DGW ``lightspeed`` stream with the
        E2EE metadata sync group; the MQTT path is answered with
        "This thread is disabled" there.  The group is detected automatically;
        pass ``sync_group`` to override it.

        Args:
            thread_id (str): The Id of the Thread to update its theme.
            theme_id (str): The Id of the theme to change to.
            wait (bool): Return the server's verdict instead of only publishing.
            sync_group (int): Lightspeed sync group to use (default: detected).
        """
        key, group = await self._resolve_thread_target(thread_id)
        if sync_group is not None:
            group = sync_group
        if group == SYNC_GROUP_E2EE:
            result = await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="43",
                queue="thread_theme",
                payload={
                    "thread_key": key,
                    "theme_fbid": theme_id,
                    "source": None,
                    "sync_group": group,
                    "payload": None,
                    "offline_threading_id": None,
                },
                sync_group=group,
                wait=wait,
            )
            return result
        payload = {
                "app_id": "772021112871879",
                "payload": json.dumps({
                    "epoch_id": int(generate_offline_threading_id()),
                    "tasks": [
                        {
                            "label": "43",
                            "payload": json.dumps({
                                "thread_key": key,
                                "theme_fbid": theme_id,
                                "source": None,
                                "sync_group": group,
                                "payload": None
                            }),
                            "queue_name": "thread_theme",
                            "task_id": self._get_task_id(),
                            "failure_count": None
                        }
                    ],
                    "version_id": "25137701082502211"
                }),
                "request_id": self._get_request_id(),
                "type": 3
            }
        if self._mqtt:
            if wait:
                return await self._apply_setting(payload)
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)
        else:
            # No MQTT listener: the DGW transport carries the same task.
            return await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="43",
                queue="thread_theme",
                payload={
                    "thread_key": key,
                    "theme_fbid": theme_id,
                    "source": None,
                    "sync_group": group,
                    "payload": None,
                    "offline_threading_id": None,
                },
                sync_group=group,
                wait=wait,
            )

    async def change_thread_emoji(
        self,
        thread_id: str,
        emoji: str,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """Set a Thread's quick reaction emoji.

        E2EE threads are updated over the DGW ``lightspeed`` stream with the
        E2EE metadata sync group; see :meth:`change_thread_theme`.

        Args:
            thread_id (str): The Thread which quick reaction to change.
            emoji (str): The emoji to set to.
            wait (bool): Return the server's verdict instead of only publishing.
            sync_group (int): Lightspeed sync group to use (default: detected).
        """
        key, group = await self._resolve_thread_target(thread_id)
        if sync_group is not None:
            group = sync_group
        if group == SYNC_GROUP_E2EE:
            result = await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="100003",
                queue="thread_quick_reaction",
                payload={
                    "thread_key": key,
                    "custom_emoji": emoji,
                    "avatar_sticker_instruction_key_id": None,
                    "sync_group": group,
                    "offline_threading_id": None,
                },
                sync_group=group,
                wait=wait,
            )
            return result
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "label": "100003",
                        "payload": json.dumps({
                            "thread_key": key,
                            "custom_emoji": emoji,
                            "sync_group": group
                        }),
                        "queue_name": "thread_quick_reaction",
                        "task_id": self._get_task_id(),
                        "failure_count": None
                    }
                ],
                "version_id": "25137701082502211"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            if wait:
                return await self._apply_setting(payload)
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)
        else:
            return await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="100003",
                queue="thread_quick_reaction",
                payload={
                    "thread_key": key,
                    "custom_emoji": emoji,
                    "avatar_sticker_instruction_key_id": None,
                    "sync_group": group,
                    "offline_threading_id": None,
                },
                sync_group=group,
                wait=wait,
            )


    async def change_nickname(
        self,
        thread_id: str,
        user_id: str,
        nickname: str,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """Set or update nickname of a participant in a thread.

        E2EE threads are updated over the DGW ``lightspeed`` stream with the
        E2EE metadata sync group; see :meth:`change_thread_theme`.

        Args:
            thread_id (str): The Thread wheere to perform the action.
            user_id (str): The user's Id to change thd name.
            nickname (str): Ths nickname you want to give.
            wait (bool): Return the server's verdict instead of only publishing.
            sync_group (int): Lightspeed sync group to use (default: detected).
        """
        key, group = await self._resolve_thread_target(thread_id)
        if sync_group is not None:
            group = sync_group
        if group == SYNC_GROUP_E2EE:
            result = await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="44",
                queue="thread_participant_nickname",
                payload={
                    "thread_key": key,
                    "contact_id": int(user_id),
                    "nickname": nickname,
                    "sync_group": group,
                    "offline_threading_id": None,
                },
                sync_group=group,
                wait=wait,
            )
            return result
        payload = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "failure_count": None,
                        "label": "44",  # EXACT from capture
                        "payload": json.dumps({
                            "thread_key": key,
                            "contact_id": int(user_id),
                            "nickname": nickname,
                            "sync_group": group
                        }),
                        "queue_name": "thread_participant_nickname",
                        "task_id": self._get_task_id()
                    }
                ],
                "version_id": "9507618899363250"  # EXACT
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }

        if self._mqtt:
            if wait:
                return await self._apply_setting(payload)
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)
        else:
            return await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="44",
                queue="thread_participant_nickname",
                payload={
                    "thread_key": key,
                    "contact_id": int(user_id),
                    "nickname": nickname,
                    "sync_group": group,
                    "offline_threading_id": None,
                },
                sync_group=group,
                wait=wait,
            )

    async def mute_thread(
        self,
        thread_id: str,
        mute_forever: bool = False,
        duration_ms: int = -1,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """
        Mute both messages and calls in a thread.

        On E2EE threads the mute task addresses the thread by its Facebook
        thread key and carries an absolute ``mute_expire_time_ms`` (captured
        behaviour); ``mute_expire_time_ms: 0`` unmutes.  Use
        :meth:`unmute_thread` for that.

        Args:
            thread_id (str): The Thread to mute.
            mute_forever (bool): If mute_forever=True, sets mute_expire_time_ms = -1 (permanent mute) and mutes the Thread for infinite time. If mute_forever=False, provide a duration in ms.
            duration_ms (int): For the time to mute a Thread.
            wait (bool): Return the server's verdict instead of only publishing.
            sync_group (int): Lightspeed sync group to use (default: detected).
        """
        key, group = await self._resolve_target_for(thread_id, sync_group)

        if group == SYNC_GROUP_E2EE:
            if mute_forever or duration_ms < 0:
                # -1 keeps the legacy "mute forever" meaning.
                expire = -1
            elif duration_ms == 0:
                expire = 0
            else:
                expire = now() + duration_ms
            return await self._publish_lightspeed_setting(
                thread_id=thread_id,
                label="144",
                queue=str(key),
                payload={
                    "thread_key": key,
                    "mailbox_type": 0,
                    "mute_expire_time_ms": expire,
                    "sync_group": group,
                },
                sync_group=group,
                wait=wait,
            )

        expire_value = -1 if mute_forever else duration_ms
        if self._mqtt:
            payload = {
                "app_id": "772021112871879",
                "payload": json.dumps({
                    "epoch_id": int(generate_offline_threading_id()),
                    "tasks": [
                        {
                            "failure_count": None,
                            "label": "144",  # Mute messages
                            "payload": json.dumps({
                                "thread_key": key,
                                "mailbox_type": 0,
                                "mute_expire_time_ms": expire_value,
                                "sync_group": group
                            }),
                            "queue_name": str(key),
                            "task_id": self._get_task_id()
                        },
                        {
                            "failure_count": None,
                            "label": "229",  # Mute calls
                            "payload": json.dumps({
                                "thread_key": key,
                                "mailbox_type": 0,
                                "mute_calls_expire_time_ms": expire_value,
                                "request_id": None,
                                "sync_group": group
                            }),
                            "queue_name": str(key),
                            "task_id": self._get_task_id()
                        }
                    ],
                    "version_id": "9507618899363250"
                }),
                "request_id": self._get_request_id(),
                "type": 3
            }
            if wait:
                return await self._apply_setting(payload)
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)
            return None

        return await self._publish_legacy_task(
            label="144",
            queue=str(key),
            payload={
                "thread_key": key,
                "mailbox_type": 0,
                "mute_expire_time_ms": expire_value,
                "sync_group": group,
            },
            sync_group=group,
            app_id="772021112871879",
            version_id="9507618899363250",
            wait=wait,
        )

    async def unmute_thread(
        self,
        thread_id: str,
        *,
        wait: bool = False,
        sync_group: Optional[int] = None,
    ):
        """Unmute a thread (``mute_expire_time_ms: 0``)."""
        return await self.mute_thread(
            thread_id,
            mute_forever=False,
            duration_ms=0,
            wait=wait,
            sync_group=sync_group,
        )


    async def restrict_user(self, user_id: str, restrict: bool = True):
        """Restrict or unrestrict a user (hide active status and filter messages without blocking other user).

        Args:
            user_id (str): The User you want to restrict.
            restrict (bool): Restricts The User if True else if restrict value is False unrestricts The User.
        """
        internal_uuid = str(uuid.uuid4())  # Generates UUID like in captured payload

        # Step 1: Send restriction command
        payload1 = {
            "app_id": "772021112871879",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "failure_count": None,
                        "label": "367",  # Restrict user
                        "payload": json.dumps({
                            "restrictee_id": int(user_id),
                            "request_id": internal_uuid,
                            "messenger_restrict_action": 0 if restrict else 1
                        }),
                        "queue_name": "messenger_restrict",
                        "task_id": self._get_task_id()
                    }
                ],
                "version_id": "9507618899363250"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            # Send restrict command
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload1), qos=1)

        # Step 2: Cleanup pinned thread reference after restriction
        if restrict and self._mqtt:
            payload2 = {
                "app_id": "772021112871879",
                "payload": json.dumps({
                    "epoch_id": int(generate_offline_threading_id()),
                    "tasks": [
                    {
                        "failure_count": None,
                        "label": "810",  # Remove pinned thread after restrict
                        "payload": json.dumps({
                            "thread_key": int(user_id)  # Using restrictee ID same as captured
                        }),
                        "queue_name": "remove_pinned_thread_on_restrict",
                        "task_id": self._get_task_id()
                    }
                ],
                "version_id": "9507618899363250"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }

            # Send follow-up pinned removal
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload2), qos=1)

    async def accept_friend_request(self, user_id: int):
        """Accept a friend request using the requester User Id. 

        Args:
            user_id (int): The User friend request to accept.   

        """
        payload = {
            "app_id": "2220391788200892",
            "payload": json.dumps({
                "epoch_id": int(generate_offline_threading_id()),
                "tasks": [
                    {
                        "failure_count": None,
                        "label": "207",  # EXACT from capture
                        "payload": json.dumps({
                            "contact_id": user_id,
                        }),
                        "queue_name": "cpq_v2",
                        "task_id": self._get_task_id()
                    }
                ],
                "version_id": "9507618899363250"
            }),
            "request_id": self._get_request_id(),
            "type": 3
        }
        if self._mqtt:
            await self._mqtt._mqttClient.publish("/ls_req", json.dumps(payload), qos=1)

