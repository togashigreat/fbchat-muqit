"""Lightspeed task publishing over the DGW ``lightspeed`` stream.

The browser does not publish thread settings on MQTT ``/ls_req``.  Both a
non-E2EE theme change and an E2EE quick-reaction change were captured going out
as a plain UTF-8 JSON document on the DGW ``lightspeed`` stream
(``wss://gateway.facebook.com/ws/lightspeed``), with the Lightspeed task queue
handled by the server-side sync groups.

The envelope is::

    {"app_id": "<DGWWebConfig.appId>", "payload": "<task batch JSON>",
     "request_id": <int>, "type": 3}

and the batch is::

    {"epoch_id": <int>, "tasks": [{"failure_count": null, "label": "<n>",
      "payload": "<task JSON>", "queue_name": "<queue>", "task_id": <int>}],
     "version_id": "<observed web build>"}

The server answers on the same stream with a step tree that reports a rejected
task as ``[5, "issueNewError", task_id, code, reason, message, …]``.

Encrypted threads are addressed with ``sync_group: 95`` (the E2EE metadata sync
group).  The same nickname task with ``sync_group: 1`` is answered with
``issueNewError … "This thread is disabled"``; with ``95`` the server accepts it
and asks for a thread refresh instead.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..logging.logger import get_logger
from ..utils.utils import generate_offline_threading_id
from .client import DGWClient, DGWConfig, DGWError, DGWNotSentError

logger = get_logger()


def _consume_future_exception(future: asyncio.Future) -> None:
    """Retrieve an abandoned waiter's exception to avoid loop warnings."""
    if not future.cancelled():
        future.exception()

__all__ = [
    "DEFAULT_APP_ID",
    "DEFAULT_VERSION_ID",
    "SYNC_GROUP_DEFAULT",
    "SYNC_GROUP_E2EE",
    "E2EE_THREAD_SYNC_DATABASE",
    "LightspeedClient",
    "LightspeedError",
    "LightspeedRejectedError",
    "LightspeedResult",
    "PinnedMessage",
    "ThreadState",
    "parse_hybrid_thread_mappings",
    "parse_lightspeed_response",
    "parse_pinned_messages",
    "parse_thread_states",
]

#: ``DGWWebConfig.appId`` for a logged-in Messenger web session.  The live
#: page reports ``2220391788200892``; the state's ``CurrentUserInitialData``
#: ``APP_ID`` carries the same value.
DEFAULT_APP_ID = "2220391788200892"

#: Lightspeed ``version_id`` observed in a live web capture.  The server
#: accepts older values for the settings tasks, so this is advisory.
DEFAULT_VERSION_ID = "30131748273097659"

#: The ordinary Messenger sync group (mailbox).
SYNC_GROUP_DEFAULT = 1

#: The E2EE metadata sync group.  Thread settings on encrypted threads are
#: queued here; the browser's E2EE Ignition worker subscribes to the same
#: group (LS database ``239``).
SYNC_GROUP_E2EE = 95

#: LS database holding the E2EE thread table.  A ``DatabaseQuery`` (``type: 1``)
#: for this database returns ``verifyHybridThreadExists`` rows that map the
#: Facebook thread key (the peer's user id) to the WhatsApp thread JID, which
#: is the ``thread_key`` the settings tasks must carry.
E2EE_THREAD_SYNC_DATABASE = 95

_LS_ENDPOINT = "wss://gateway.facebook.com/ws"
_LS_SERVICE = "lightspeed"

class LightspeedError(Exception):
    """Base class for Lightspeed transport failures."""

class LightspeedRejectedError(LightspeedError):
    """The server answered a task with ``issueNewError``."""

    def __init__(self, result: "LightspeedResult") -> None:
        message = result.error_message or result.error_reason or "task rejected"
        super().__init__(message)
        self.result = result
        self.message = message

@dataclass(frozen=True, slots=True)
class LightspeedResult:
    """One correlated Lightspeed response."""

    request_id: int
    raw: str
    """The whole response document, for diagnostics."""

    payload: Optional[str]
    """The inner ``payload`` JSON string, or ``None`` when absent."""

    steps: Any
    """The decoded step tree (``payload["step"]``), or ``None``."""

    dependencies: tuple[str, ...]
    """The ``sp`` dependency names the step tree references."""

    error_code: Optional[int]
    error_reason: Optional[str]
    error_message: Optional[str]

    @property
    def accepted(self) -> bool:
        """True when the step tree carried no ``issueNewError`` node."""
        return self.error_message is None and self.error_reason is None

    def verdict(self) -> dict:
        """The ``{"status": …}`` shape used by the other setting methods."""
        if self.accepted:
            return {"status": "accepted"}
        return {"status": "rejected", "message": self.error_message or self.error_reason}

def _find_error(node: Any) -> Optional[tuple[Optional[int], Optional[str], Optional[str]]]:
    """Return ``(code, reason, message)`` for the first ``issueNewError`` step."""
    if isinstance(node, list):
        if len(node) >= 2 and node[0] == 5 and node[1] == "issueNewError":
            code = node[3] if len(node) > 3 else None
            reason = node[4] if len(node) > 4 else None
            message = node[5] if len(node) > 5 else None
            return (
                code if isinstance(code, int) else None,
                reason if isinstance(reason, str) else None,
                message if isinstance(message, str) else None,
            )
        for child in node:
            found = _find_error(child)
            if found is not None:
                return found
    elif isinstance(node, dict):
        for child in node.values():
            found = _find_error(child)
            if found is not None:
                return found
    return None

def _int_arg(value: Any) -> Optional[int]:
    """Read one ``[19, "<n>"]`` step argument as an int."""
    if isinstance(value, list) and len(value) == 2 and value[0] == 19:
        try:
            return int(value[1])
        except (TypeError, ValueError):
            return None
    if isinstance(value, int):
        return value
    return None

def _str_arg(value: Any) -> Optional[str]:
    """Read one ``[19, "<n>"]`` step argument as its decimal string."""
    if isinstance(value, list) and len(value) == 2 and value[0] == 19:
        return str(value[1])
    if isinstance(value, (str, int)):
        return str(value)
    return None

#: Steps that carry the Facebook-thread-key ↔ WhatsApp-thread-JID mapping.
#: The two step types list the pair in opposite orders.
_HYBRID_MAPPING_STEPS = (
    "verifyHybridThreadExists",
    "updateThreadAuthorityAndMappingWithOTIDFromJID",
)

def parse_hybrid_thread_mappings(steps: Any) -> dict[int, int]:
    """Extract ``{whatsapp_thread_jid: facebook_thread_key}`` from LS sync steps.

    E2EE threads are hybrid: the Facebook thread key is a synthetic thread
    fbid, while the WhatsApp thread JID is the peer's user id (or the group
    id).  Lightspeed settings tasks must carry the **Facebook thread key**.

    ``verifyHybridThreadExists`` carries ``(facebook_key, whatsapp_jid)``;
    ``updateThreadAuthorityAndMappingWithOTIDFromJID`` carries
    ``(whatsapp_jid, facebook_key)``.  Both appear in the database 95 snapshot.
    """
    mappings: dict[int, int] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            if (
                len(node) >= 4
                and node[0] == 5
                and node[1] in _HYBRID_MAPPING_STEPS
            ):
                first = _int_arg(node[2])
                second = _int_arg(node[3])
                if first is not None and second is not None:
                    if node[1] == "verifyHybridThreadExists":
                        fb_key, wa_jid = first, second
                    else:
                        wa_jid, fb_key = first, second
                    if wa_jid != fb_key:
                        mappings[wa_jid] = fb_key
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            for child in node.values():
                walk(child)

    walk(steps)
    return mappings

def _epoch_id() -> int:
    """A Facebook-style epoch id (milliseconds << 22 | counter | 42)."""
    return (int(time.time() * 1000) << 22) | 42

@dataclass(frozen=True, slots=True)
class PinnedMessage:
    """One pinned message, as recorded in an LS database snapshot."""

    message_id: str
    """The message's offline threading id (a decimal string)."""

    timestamp_ms: int
    """When the pin was set, in milliseconds."""

    thread_key: int
    """The Facebook thread key the pin belongs to."""

def parse_pinned_messages(steps: Any) -> dict[int, tuple[PinnedMessage, ...]]:
    """Extract ``{facebook_thread_key: (PinnedMessage, …)}`` from LS sync steps.

    The snapshot carries one ``setOrUnsetPinnedMessage`` step per pinned
    message, with ``(offline_threading_id, timestamp_ms, state, thread_key)``;
    ``state == 1`` means pinned.  ``clearPinnedMessages`` steps are the
    transaction's truncate and carry no message, so they are ignored.
    """
    found: dict[int, list[PinnedMessage]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            if (
                len(node) >= 6
                and node[0] == 5
                and node[1] == "setOrUnsetPinnedMessage"
            ):
                message_id = _str_arg(node[2])
                timestamp = _int_arg(node[3])
                state = _int_arg(node[4])
                thread_key = _int_arg(node[5])
                if (
                    message_id
                    and timestamp is not None
                    and thread_key is not None
                    and (state is None or state == 1)
                ):
                    found.setdefault(thread_key, []).append(
                        PinnedMessage(
                            message_id=message_id,
                            timestamp_ms=timestamp,
                            thread_key=thread_key,
                        )
                    )
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            for child in node.values():
                walk(child)

    walk(steps)
    return {
        thread_key: tuple(sorted(values, key=lambda p: p.timestamp_ms))
        for thread_key, values in found.items()
    }

@dataclass(frozen=True, slots=True)
class ThreadState:
    """Per-thread state read from an LS database snapshot.

    Covers what GraphQL does not report for E2EE threads: mute, read receipts
    and the message-sharing/typing metadata blob.
    """

    thread_key: int
    mute_expire_time_ms: int = 0
    """Absolute ms until which messages are muted; ``0`` = not muted."""

    mute_calls_expire_time_ms: int = 0
    """Absolute ms until which calls are muted; ``0`` = not muted."""

    notification_settings: int = 0
    read_receipts_disabled: bool = False
    limit_sharing_enabled: Optional[bool] = None
    """Message sharing (``is_limit_sharing_enabled``); ``None`` when unknown."""

    sharing_level: Optional[str] = None
    theme_fbid: Optional[str] = None
    is_typing_indicator_disabled: Optional[bool] = None

#: Index of each field in ``updateOrInsertThread`` arguments.
_UPSERT_INDEX = {
    "thread_key": 7,
    "mute_expire": 14,
    "mute_calls_expire": 16,
    "notifications": 19,
    "theme_fbid": 37,
    "read_receipts_disabled": 102,
    "read_receipts_disabled_v2": 103,
}

#: ``deleteThenInsertThread`` uses a slightly different layout.
_INSERT_INDEX = {
    "thread_key": 7,
    "mute_expire": 14,
    "mute_calls_expire": 15,
    "notifications": 16,
    "theme_fbid": 34,
}

def _step_value(value: Any) -> Any:
    """Read one LS step argument (``[19,"n"]`` ints, ``[9]`` null, else raw)."""
    if isinstance(value, list):
        if len(value) == 2 and value[0] == 19:
            try:
                return int(value[1])
            except (TypeError, ValueError):
                return None
        if len(value) == 1 and value[0] == 9:
            return None
    return value

def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    return None

def _thread_metadata(args: list[Any]) -> Optional[dict]:
    """Find the JSON metadata blob in an ``updateOrInsertThread`` row.

    The index differs between builds (107 in some builds, 108 in the live
    payload), so the blob is located by content.
    """
    for value in args:
        if not isinstance(value, str) or not value.startswith("{"):
            continue
        try:
            parsed = json.loads(value)
        except ValueError:
            continue
        if isinstance(parsed, dict) and (
            "is_limit_sharing_enabled" in parsed or "sharing_level" in parsed
        ):
            return parsed
    return None

def _state_from_args(thread_key: int, args: list[Any], index: dict) -> ThreadState:
    def at(name: str) -> Any:
        position = index.get(name)
        if position is None or position >= len(args):
            return None
        return _step_value(args[position])

    mute = _as_int(at("mute_expire")) or 0
    calls = _as_int(at("mute_calls_expire")) or 0
    notifications = _as_int(at("notifications")) or 0
    read_disabled = bool(_as_int(at("read_receipts_disabled")) or 0)
    if not read_disabled:
        read_disabled = bool(_as_int(at("read_receipts_disabled_v2")) or 0)
    theme = at("theme_fbid")
    theme_fbid = str(theme) if theme not in (None, 0) else None

    metadata = _thread_metadata(args)
    limit_sharing = None
    sharing_level = None
    typing_disabled = None
    if metadata is not None:
        if "is_limit_sharing_enabled" in metadata:
            limit_sharing = bool(metadata["is_limit_sharing_enabled"])
        sharing_level = metadata.get("sharing_level")
        if "is_typing_indicator_disabled" in metadata:
            typing_disabled = bool(metadata["is_typing_indicator_disabled"])
        if theme_fbid is None and metadata.get("theme_fbid"):
            theme_fbid = str(metadata["theme_fbid"])

    return ThreadState(
        thread_key=thread_key,
        mute_expire_time_ms=mute,
        mute_calls_expire_time_ms=calls,
        notification_settings=notifications,
        read_receipts_disabled=read_disabled,
        limit_sharing_enabled=limit_sharing,
        sharing_level=sharing_level,
        theme_fbid=theme_fbid,
        is_typing_indicator_disabled=typing_disabled,
    )

def parse_thread_states(steps: Any) -> dict[int, ThreadState]:
    """Extract ``{thread_key: ThreadState}`` from LS sync steps."""
    states: dict[int, ThreadState] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            if len(node) >= 4 and node[0] == 5 and isinstance(node[1], str):
                step = node[1]
                index = None
                if step == "updateOrInsertThread":
                    index = _UPSERT_INDEX
                elif step == "deleteThenInsertThread":
                    index = _INSERT_INDEX
                if index is not None:
                    args = node[2:]
                    key = _step_value(args[index["thread_key"]]) if len(args) > index["thread_key"] else None
                    if isinstance(key, int):
                        states[key] = _state_from_args(key, args, index)
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            for child in node.values():
                walk(child)

    walk(steps)
    return states

def parse_lightspeed_response(raw: str, *, request_id: int) -> LightspeedResult:
    """Parse one DGW Lightspeed response document."""
    document = json.loads(raw)
    payload = document.get("payload")
    steps = None
    if isinstance(payload, str):
        try:
            decoded = json.loads(payload)
        except ValueError:
            decoded = None
        if isinstance(decoded, dict):
            steps = decoded.get("step")
    dependencies = document.get("sp") or ()
    found = _find_error(steps) if steps is not None else None
    code, reason, message = found if found is not None else (None, None, None)
    return LightspeedResult(
        request_id=request_id,
        raw=raw,
        payload=payload if isinstance(payload, str) else None,
        steps=steps,
        dependencies=tuple(dep for dep in dependencies if isinstance(dep, str)),
        error_code=code,
        error_reason=reason,
        error_message=message,
    )

class LightspeedClient:
    """Publish Lightspeed tasks over a DGW ``lightspeed`` stream.

    The client keeps one gateway websocket and opens a short-lived stream per
    task, which is enough for a request/response exchange.  Rejected tasks are
    returned as :class:`LightspeedResult` values; the caller decides whether to
    raise.  A transport failure raises :class:`LightspeedError`.
    """

    def __init__(
        self,
        session,
        *,
        fb_id: str,
        device_id: str,
        user_agent: str,
        cookie_header: str,
        app_id: str = DEFAULT_APP_ID,
        version_id: str = DEFAULT_VERSION_ID,
        endpoint: str = _LS_ENDPOINT,
        service: str = _LS_SERVICE,
        region_hint: Optional[str] = None,
        timeout: float = 15.0,
    ) -> None:
        self._session = session
        self._app_id = app_id
        self._version_id = version_id
        self._timeout = timeout
        self._config = DGWConfig(
            fb_id=str(fb_id),
            device_id=str(device_id),
            user_agent=user_agent,
            cookie_header=cookie_header,
            endpoint=endpoint,
            service=service,
            region_hint=region_hint,
        )
        self._dgw: Optional[DGWClient] = None
        self._next_request_id = 1000
        self._lock = asyncio.Lock()
        #: Parsed database snapshots, keyed by database id, with the monotonic
        #: time they were fetched.  Snapshots are large and reused.
        self._snapshot_cache: dict[int, tuple[float, Any]] = {}
        self._snapshot_ttl = 60.0

    @property
    def app_id(self) -> str:
        return self._app_id

    @property
    def version_id(self) -> str:
        return self._version_id

    async def connect(self) -> None:
        if self._dgw is not None and not getattr(self._dgw, "_closed", False):
            return
        async with self._lock:
            if self._dgw is not None:
                if not getattr(self._dgw, "_closed", False):
                    return
                dead = self._dgw
                self._dgw = None
                try:
                    await dead.close()
                except Exception as exc:  # noqa: BLE001 - replacing a dead link
                    logger.debug("Lightspeed dead gateway close failed: %s", exc)
            dgw = DGWClient(self._session, self._config)
            try:
                await dgw.connect()
            except BaseException:
                # A half-open gateway must not be left behind for the next
                # publish to reuse.
                try:
                    await dgw.close()
                except BaseException:  # noqa: BLE001 - preserve the original error
                    pass
                raise
            self._dgw = dgw

    async def close(self) -> None:
        async with self._lock:
            dgw = self._dgw
            self._dgw = None
        if dgw is not None:
            try:
                await dgw.close()
            except Exception as exc:  # noqa: BLE001 - close is cleanup
                logger.debug("Lightspeed gateway close failed: %s", exc)

    def _allocate_request_id(self) -> int:
        value = self._next_request_id
        self._next_request_id += 1
        if self._next_request_id > 0x7FFF:
            self._next_request_id = 1000
        return value

    def build_envelope(
        self,
        *,
        label: str,
        queue: str,
        payload: dict,
        sync_group: int = SYNC_GROUP_DEFAULT,
        task_id: Optional[int] = None,
        request_id: Optional[int] = None,
        version_id: Optional[str] = None,
        app_id: Optional[str] = None,
    ) -> bytes:
        """Build the exact JSON document the browser sends for one task.

        ``payload`` is the inner task object; ``sync_group`` belongs to the
        task's own JSON (the server echoes it back in the follow-up task), not
        to the batch.
        """
        request_id = request_id if request_id is not None else self._allocate_request_id()
        task_id = task_id if task_id is not None else request_id
        task = {
            "failure_count": None,
            "label": label,
            "payload": json.dumps(payload, ensure_ascii=False),
            "queue_name": queue,
            "task_id": task_id,
        }
        batch = {
            "epoch_id": int(generate_offline_threading_id()),
            "tasks": [task],
            "version_id": version_id or self._version_id,
        }
        envelope = {
            "app_id": app_id or self._app_id,
            "payload": json.dumps(batch, ensure_ascii=False),
            "request_id": request_id,
            "type": 3,
        }
        return json.dumps(envelope, ensure_ascii=False).encode("utf-8")

    async def publish_task(
        self,
        *,
        label: str,
        queue: str,
        payload: dict,
        sync_group: int = SYNC_GROUP_DEFAULT,
        timeout: Optional[float] = None,
        on_response: Optional[Callable[[LightspeedResult], None]] = None,
    ) -> LightspeedResult:
        """Publish one task and return the correlated response.

        Raises :class:`LightspeedError` on a transport failure and
        :class:`TimeoutError` when no response arrives in time.
        """
        await self.connect()
        dgw = self._dgw
        if dgw is None:
            raise DGWNotSentError("lightspeed gateway is not connected")
        request_id = self._allocate_request_id()
        frame = self.build_envelope(
            label=label, queue=queue, payload=payload,
            sync_group=sync_group, request_id=request_id,
        )
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[LightspeedResult] = loop.create_future()
        # The waiter may be failed during establishment, before the caller
        # reaches its await; consume that exception either way.
        waiter.add_done_callback(_consume_future_exception)

        def on_data(text: str) -> None:
            try:
                document = json.loads(text)
            except ValueError:
                return
            if document.get("request_id") != request_id:
                # Sync pushes carry ``request_id: null``; they are not the
                # answer to this task and are ignored here.
                return
            if not waiter.done():
                waiter.set_result(
                    parse_lightspeed_response(text, request_id=request_id)
                )

        def on_termination(reason: str) -> None:
            if not waiter.done():
                waiter.set_exception(
                    LightspeedError(f"stream terminated: {reason}")
                )

        try:
            stream = await dgw.open_raw_stream(
                frame,
                parameters=b"{}",
                on_data=on_data,
            )
        except BaseException:
            if not waiter.done():
                waiter.cancel()
            raise
        # Attach termination handling before the first await.  If the stream
        # already died while its body was being sent, settle the waiter now.
        stream.on_termination = on_termination
        if getattr(stream, "_closed", False) and not waiter.done():
            waiter.set_exception(LightspeedError("stream closed"))
        try:
            result = await asyncio.wait_for(
                waiter, timeout=timeout or self._timeout
            )
        finally:
            await stream.cancel()
        # A task may change thread state (pins, mute, …), so a cached snapshot
        # can no longer be trusted.
        self.invalidate_snapshots()
        if on_response is not None:
            on_response(result)
        return result

    def invalidate_snapshots(self) -> None:
        """Drop cached database snapshots (after a write)."""
        self._snapshot_cache.clear()

    async def publish_setting(
        self,
        *,
        label: str,
        queue: str,
        payload: dict,
        sync_group: int,
        timeout: Optional[float] = None,
    ) -> LightspeedResult:
        """Publish a thread-setting task, retrying only when retry is safe.

        A retry is safe only when the task body was never transmitted
        (:class:`DGWNotSentError`, which includes an establishment timeout or
        rejection).  Once the body may have reached the server a failure is
        ambiguous: the setting may already be applied, so it is closed out and
        re-raised instead of being sent a second time.
        """
        try:
            return await self.publish_task(
                label=label, queue=queue, payload=payload,
                sync_group=sync_group, timeout=timeout,
            )
        except DGWNotSentError:
            await self.close()
            return await self.publish_task(
                label=label, queue=queue, payload=payload,
                sync_group=sync_group, timeout=timeout,
            )
        except (DGWError, LightspeedError, asyncio.TimeoutError):
            # The request may have been delivered (or its outcome is unknown).
            # Do not retry; drop the connection so the next call starts clean.
            await self.close()
            raise

    async def sync_thread_keys(
        self,
        *,
        database: int = E2EE_THREAD_SYNC_DATABASE,
        sync_params: Optional[dict] = None,
        timeout: Optional[float] = None,
    ) -> dict[int, int]:
        """Read the hybrid thread mapping from an LS database snapshot.

        Returns ``{whatsapp_thread_jid: facebook_thread_key}`` for the E2EE
        threads in ``database`` (95 by default).  A failure yields an empty
        mapping; callers fall back to the key they were given.
        """
        steps = await self.sync_database(
            database=database, sync_params=sync_params, timeout=timeout
        )
        return parse_hybrid_thread_mappings(steps)

    async def fetch_pinned_messages(
        self,
        *,
        database: int = E2EE_THREAD_SYNC_DATABASE,
        sync_params: Optional[dict] = None,
        timeout: Optional[float] = None,
    ) -> dict[int, tuple["PinnedMessage", ...]]:
        """Read pinned messages per thread from an LS database snapshot.

        Returns ``{facebook_thread_key: (PinnedMessage, …)}``.  The GraphQL
        thread view does not expose pins for E2EE threads; the Lightspeed
        ``setOrUnsetPinnedMessage`` rows are the authoritative source.
        """
        steps = await self.sync_database(
            database=database, sync_params=sync_params, timeout=timeout
        )
        return parse_pinned_messages(steps)

    async def fetch_thread_states(
        self,
        *,
        database: int = E2EE_THREAD_SYNC_DATABASE,
        sync_params: Optional[dict] = None,
        timeout: Optional[float] = None,
    ) -> dict[int, ThreadState]:
        """Read per-thread mute / read-receipt / sharing state.

        Returns ``{facebook_thread_key: ThreadState}`` from the database 95
        snapshot, which carries settings GraphQL does not report for E2EE
        threads.
        """
        steps = await self.sync_database(
            database=database, sync_params=sync_params, timeout=timeout
        )
        return parse_thread_states(steps)

    async def sync_database(
        self,
        *,
        database: int = E2EE_THREAD_SYNC_DATABASE,
        sync_params: Optional[dict] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Fetch one LS database snapshot and return its decoded step tree.

        The snapshot is large (100 KB+ for database 95) and is reused by both
        the thread-key mapping and the pinned-message read, so the result is
        cached briefly.
        """
        cached = self._snapshot_cache.get(database)
        if cached is not None:
            fetched_at, steps = cached
            if time.monotonic() - fetched_at < self._snapshot_ttl:
                return steps

        await self.connect()
        dgw = self._dgw
        if dgw is None:
            raise DGWNotSentError("lightspeed gateway is not connected")
        request_id = self._allocate_request_id()
        query = {
            "database": database,
            "version": self._version_id,
            "epoch_id": _epoch_id(),
            "failure_count": 0,
            "sync_params": json.dumps(
                sync_params or {"locale": "en_GB"}, ensure_ascii=False
            ),
        }
        frame = json.dumps(
            {
                "app_id": self._app_id,
                "payload": json.dumps(query, ensure_ascii=False),
                "request_id": request_id,
                "type": 1,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[Any] = loop.create_future()
        waiter.add_done_callback(_consume_future_exception)

        def on_data(text: str) -> None:
            if waiter.done():
                return
            try:
                document = json.loads(text)
            except ValueError:
                return
            if document.get("request_id") != request_id:
                return
            try:
                payload = json.loads(document.get("payload") or "{}")
            except ValueError:
                payload = {}
            waiter.set_result(payload.get("step"))

        def on_termination(reason: str) -> None:
            if not waiter.done():
                waiter.set_exception(
                    LightspeedError(f"stream terminated: {reason}")
                )

        try:
            stream = await dgw.open_raw_stream(
                frame,
                parameters=b"{}",
                on_data=on_data,
            )
        except BaseException:
            if not waiter.done():
                waiter.cancel()
            raise
        # Attach termination handling before the first await.  If the stream
        # already died while its body was being sent, settle the waiter now.
        stream.on_termination = on_termination
        if getattr(stream, "_closed", False) and not waiter.done():
            waiter.set_exception(LightspeedError("stream closed"))
        try:
            steps = await asyncio.wait_for(
                waiter, timeout=timeout or max(self._timeout, 30.0)
            )
        finally:
            await stream.cancel()
        self._snapshot_cache[database] = (time.monotonic(), steps)
        return steps
