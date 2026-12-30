"""E2EE metadata mailbox: the live source of encrypted-thread settings events.

Encrypted threads keep their nickname, theme and quick-reaction state in a
per-user **metadata mailbox** served on the DGW ``lightspeed`` stream
(database ``239``).  This module subscribes to it and turns incoming deltas into
events.  It deliberately keeps **no state**: the server has no replay buffer, so
anything accumulated locally would be an incomplete cache that silently looks
authoritative.  Reading a thread's current settings is not possible through this
client; callers get an explicit error instead.

Wire shape, captured live:

1. ``FBMessengerMailboxQuery`` (doc ``27889457080696458``) returns the current
   cursor (``iris_inactive_subscription_uq_seq_id`` + domain) for the *E2EE*
   device id — ``<MqttWebDeviceID.clientID>[:-2] + "_2"``.
2. A ``type: 2`` Lightspeed envelope subscribes that device to database 239::

       {"app_id": "2220391788200892",
        "device_id": "<e2ee device id>",
        "payload": "{\\"database\\":239,\\"epoch_id\\":0,\\"failure_count\\":0,
                     \\"last_applied_cursor\\":\\"{\\\\\\"seq_id\\\\\\":<n>}\\",
                     \\"sync_params\\":\\"...\\",\\"version\\":-3}",
        "request_id": <int>, "type": 2}

   ``request_id`` **must be an integer** (``LSPlatformRequestId.generate()``
   starts at 4); a UUID string is silently ignored and the server ends the
   stream.
3. Responses are JSON frames whose ``payload`` is **base64-encoded
   ``LSResponse`` protobuf** (not a step tree)::

       1 controlHeader bytes | 2 operations repeated | 3 transactionParams
       Operation: 1 subscribe | 2 resnapshot | 3 delta | 4 noop | 5 failure

   A ``delta`` carries a JSON string with
   ``{"data": {"mi_realtime_messaging_payloads": [...]}}``.

An older cursor answers ``resnapshot`` with ``Iris_IrisQueueOverflowException``:
the mailbox is a live feed, not a history.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from google.protobuf.message import DecodeError

from ..dgw.proto import MDCoreSyncProtobuf_pb2 as ls_pb2
from ..logging.logger import get_logger
from ..dgw.client import DGWClient, DGWConfig
from .admin import AdminMessage, admin_from_mailbox_entry

logger = get_logger()

__all__ = [
    "E2EEMailbox",
    "MailboxDelta",
    "decode_ls_response",
    "parse_mailbox_payloads",
    "NICKNAME_TYPENAME",
    "THEME_TYPENAME",
    "QUICK_REACTION_TYPENAME",
    "ADMIN_TYPENAME",
]

#: ``ServerAppID.app_id`` / ``DGWWebConfig.appId`` for a logged-in session.
DEFAULT_APP_ID = "2220391788200892"
#: ``FBMessengerE2EEUQPPDeltasQuery`` doc id (the mailbox query).
E2EE_DELTA_DOC_ID = "29811210615143403"
#: ``FBMessengerMailboxQuery`` doc id (the cursor query).
MAILBOX_CURSOR_DOC_ID = "27889457080696458"
#: LS database holding the E2EE metadata mailbox.
MAILBOX_DATABASE = 239

#: Typenames that change thread settings.
NICKNAME_TYPENAME = "FBSetParticipantNicknameMessagingPayload"
THEME_TYPENAME = "FBChangeThreadThemeMessagingPayload"
QUICK_REACTION_TYPENAME = "FBChangeQuickReactionMessagingPayload"
#: The admin-message envelope that carries the same changes as a bubble.
ADMIN_TYPENAME = "FBGenericMessageMessagingPayload"

#: Typenames this module turns into events.
SETTING_TYPENAMES = (
    NICKNAME_TYPENAME,
    THEME_TYPENAME,
    QUICK_REACTION_TYPENAME,
    ADMIN_TYPENAME,
)

def _opt_int(message, name: str) -> Optional[int]:
    return int(getattr(message, name)) if message.HasField(name) else None

def _opt_str(message, name: str) -> Optional[str]:
    return getattr(message, name) if message.HasField(name) else None

def decode_ls_response(raw: bytes) -> list[dict]:
    """Decode one ``LSResponse`` protobuf into operation dicts.

    Returns ``{"type": "subscribe"|"resnapshot"|"delta"|"noop"|"failure", …}``
    entries in wire order.  ``delta`` carries the JSON string in ``delta``.
    """
    response = ls_pb2.LSResponse()
    try:
        response.ParseFromString(raw)
    except (DecodeError, UnicodeDecodeError):
        return []

    operations: list[dict] = []
    for operation in response.operations:
        branch = operation.WhichOneof("operation")
        if branch == "subscribe":
            sub = operation.subscribe
            operations.append({
                "type": "subscribe",
                "group_id": _opt_int(sub, "groupId"),
                "subscribed_seq_id": _opt_int(sub, "subscribedSeqId"),
                "latest_seq_id": _opt_int(sub, "latestSeqId"),
            })
        elif branch == "resnapshot":
            sub = operation.resnapshot
            snapshot = sub.snapshotPayload if sub.HasField("snapshotPayload") else b""
            operations.append({
                "type": "resnapshot",
                "group_id": _opt_int(sub, "groupId"),
                "error_message": _opt_str(sub, "errorMessage") or "",
                "error_type": _opt_int(sub, "errorType"),
                "snapshot_bytes": len(snapshot),
            })
        elif branch == "delta":
            sub = operation.delta
            operations.append({
                "type": "delta",
                "group_id": _opt_int(sub, "groupId"),
                "delta": _opt_str(sub, "delta") or "",
            })
        elif branch == "failure":
            sub = operation.failure
            operations.append({
                "type": "failure",
                "group_id": _opt_int(sub, "groupId"),
                "error_message": _opt_str(sub, "errorMessage") or "",
            })
        elif branch == "noop":
            operations.append({"type": "noop"})
    return operations

@dataclass(frozen=True, slots=True)
class MailboxDelta:
    """One mailbox payload entry."""

    seq_id: int
    thread_key: int
    typename: str
    payload: Mapping[str, Any]

    @property
    def admin(self) -> Optional[AdminMessage]:
        """The decoded admin message this entry carries, if any.

        Settings changes are also delivered as an admin message (the
        "You changed the theme to …" bubble).
        """
        return admin_from_mailbox_entry(dict(self.payload))

def parse_mailbox_payloads(document: str) -> list[MailboxDelta]:
    """Parse a delta JSON document into :class:`MailboxDelta` values."""
    try:
        data = json.loads(document)
    except ValueError:
        return []
    payloads = ((data.get("data") or {}).get("mi_realtime_messaging_payloads")) or []
    deltas: list[MailboxDelta] = []
    for entry in payloads:
        if not isinstance(entry, dict):
            continue
        typename = entry.get("__typename")
        thread_key = entry.get("thread_key")
        if not isinstance(typename, str) or thread_key is None:
            continue
        try:
            key = int(thread_key)
        except (TypeError, ValueError):
            continue
        try:
            seq = int(entry.get("uq_seq_id"))
        except (TypeError, ValueError):
            seq = 0
        deltas.append(
            MailboxDelta(seq_id=seq, thread_key=key, typename=typename, payload=entry)
        )
    return deltas

class E2EEMailbox:
    """A live subscription to the E2EE metadata mailbox.

    ``start()`` connects, resolves the cursor and subscribes.  Each delta is
    handed to ``on_delta`` and each admin bubble to ``on_admin``; nothing is
    retained.  The subscription reconnects with backoff when the server ends the
    stream.
    """

    def __init__(
        self,
        session,
        *,
        fb_id: str,
        device_id: str,
        user_agent: str,
        cookie_header: str,
        cursor_fetcher: Callable[[str], Any],
        app_id: str = DEFAULT_APP_ID,
        on_delta: Optional[Callable[[list[MailboxDelta]], None]] = None,
        on_admin: Optional[Callable[[AdminMessage], None]] = None,
        reconnect: bool = True,
    ) -> None:
        self._session = session
        self._fb_id = str(fb_id)
        self._device_id = device_id
        self._user_agent = user_agent
        self._cookie_header = cookie_header
        self._cursor_fetcher = cursor_fetcher
        self._app_id = app_id
        self._on_delta = on_delta
        self._on_admin = on_admin
        self._reconnect = reconnect

        self._last_seq: Optional[int] = None
        """Latest sequence id seen on this connection; not persisted."""

        self._dgw: Optional[DGWClient] = None
        self._stream = None
        self._task: Optional[asyncio.Task[None]] = None
        self._stop = asyncio.Event()
        self._closed = False
        self._next_request_id = 4

    @property
    def last_seq(self) -> Optional[int]:
        """The latest mailbox sequence id seen since this process started."""
        return self._last_seq

    # -- lifecycle ------------------------------------------------------
    async def start(self) -> None:
        """Connect and subscribe; returns once the subscription is live."""
        if self._task is not None:
            return
        self._stop.clear()
        self._closed = False
        ready = asyncio.Event()
        self._task = asyncio.create_task(self._run(ready))
        await ready.wait()

    async def close(self) -> None:
        self._closed = True
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._close_connection()

    async def _close_connection(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                await stream.cancel()
            except Exception:  # noqa: BLE001
                pass
        dgw = self._dgw
        self._dgw = None
        if dgw is not None:
            try:
                await dgw.close()
            except Exception:  # noqa: BLE001
                pass

    async def _run(self, ready: asyncio.Event) -> None:
        delay = 2.0
        first = True
        while not self._stop.is_set() and not self._closed:
            try:
                terminated = await self._subscribe_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect on any failure
                logger.warning(f"E2EE mailbox subscription failed: {exc}")
                if first:
                    first = False
                    ready.set()
                await self._close_connection()
                if not self._reconnect or self._stop.is_set():
                    break
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60.0)
                continue

            if first:
                first = False
                ready.set()
            delay = 2.0
            # The stream stays open until the server ends it (or the socket
            # dies); reconnect when either happens.
            while not self._stop.is_set() and not self._closed:
                if terminated.is_set():
                    break
                dgw = self._dgw
                if dgw is not None and getattr(dgw, "_closed", False):
                    break
                await asyncio.sleep(0.5)
            await self._close_connection()
            if self._stop.is_set() or self._closed or not self._reconnect:
                break
            await asyncio.sleep(delay)

    async def _subscribe_once(self) -> asyncio.Event:
        seq, domain = await self._fetch_cursor()
        config = DGWConfig(
            fb_id=self._fb_id,
            device_id=self._device_id,
            user_agent=self._user_agent,
            cookie_header=self._cookie_header,
            service="lightspeed",
        )
        dgw = DGWClient(self._session, config)
        await dgw.connect()
        self._dgw = dgw
        request_id = self._next_request_id
        self._next_request_id += 1
        frame = self._subscribe_frame(seq, domain, request_id)
        terminated = asyncio.Event()

        def on_data(text: str) -> None:
            self._handle_frame(text)

        def on_termination(_reason: str) -> None:
            terminated.set()

        stream = await dgw.open_raw_stream(
            frame, parameters=b"{}", on_data=on_data, on_termination=on_termination
        )
        self._stream = stream
        logger.debug(f"E2EE mailbox subscribed at seq {seq}")
        return terminated

    def _subscribe_frame(self, seq: int, domain: Optional[str], request_id: int) -> bytes:
        sync_params = {
            "user_agent": "WMI Web",
            "snapshot_at_ms": int(time.time() * 1000),
            "prevalidated_graphql_doc_id": E2EE_DELTA_DOC_ID,
            "graphql_variables": "{}",
        }
        if domain:
            sync_params["current_iris_domain"] = domain
        payload = json.dumps({
            "database": MAILBOX_DATABASE,
            "epoch_id": 0,
            "failure_count": 0,
            "last_applied_cursor": json.dumps({"seq_id": seq}),
            "sync_params": json.dumps(sync_params),
            "version": -3,
        })
        return json.dumps({
            "app_id": self._app_id,
            "device_id": self._device_id,
            "payload": payload,
            "request_id": request_id,
            "type": 2,
        }).encode("utf-8")

    async def _fetch_cursor(self) -> tuple[int, Optional[str]]:
        """Current mailbox cursor for this device (resolved by the caller)."""
        seq, domain = await self._cursor_fetcher(self._device_id)
        return int(seq), domain

    # -- frames ---------------------------------------------------------
    def _handle_frame(self, text: str) -> None:
        try:
            document = json.loads(text)
        except ValueError:
            logger.debug("E2EE mailbox frame was not JSON")
            return
        encoded = document.get("payload")
        if not isinstance(encoded, str):
            return
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            logger.debug("E2EE mailbox payload was not base64")
            return
        try:
            operations = decode_ls_response(raw)
        except ValueError as exc:
            logger.warning(f"Could not decode LSResponse: {exc}")
            return
        for operation in operations:
            kind = operation["type"]
            if kind == "subscribe":
                latest = operation.get("latest_seq_id")
                if isinstance(latest, int):
                    self._last_seq = latest
            elif kind == "delta":
                deltas = parse_mailbox_payloads(operation.get("delta") or "")
                if not deltas:
                    continue
                self._last_seq = max(d.seq_id for d in deltas)
                relevant = [d for d in deltas if d.typename in SETTING_TYPENAMES]
                if not relevant:
                    continue
                if self._on_delta is not None:
                    try:
                        self._on_delta(relevant)
                    except Exception as exc:  # noqa: BLE001 - listener errors are local
                        logger.warning(f"Mailbox delta listener failed: {exc}")
                if self._on_admin is not None:
                    for delta in relevant:
                        if delta.typename != ADMIN_TYPENAME:
                            continue
                        admin = delta.admin
                        if admin is None:
                            continue
                        try:
                            self._on_admin(admin)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(f"Mailbox admin listener failed: {exc}")
            elif kind == "resnapshot":
                logger.warning(
                    "E2EE mailbox asked for a resnapshot "
                    f"({operation.get('error_message') or operation.get('error_type')}); "
                    "changes made while disconnected were not delivered"
                )
            elif kind == "failure":
                logger.warning(
                    f"E2EE mailbox sync failure: {operation.get('error_message')}"
                )
