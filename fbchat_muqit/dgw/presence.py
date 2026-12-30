"""``PresenceUnifiedJSON`` request-stream client.

Ports the browser's ``PresenceUnifiedClient`` / ``FBPresenceUnifiedClientSingleton``:

* the stream is opened with method ``PresenceUnifiedJSON`` and a JSON request
  body carrying ``appFamily``, ``pollingMode``, ``appId``, an initial
  ``presenceReportingRequest`` and ``publishEncoding``;
* when the server reports ``FlowStatus.Started`` the client reports its desired
  availability (``IDLE`` by default), exactly as the browser does;
* incoming ``presenceUpdates`` are merged into a contact map;
* ``report_availability`` and ``change_active_status`` send acknowledged
  amendments.

Reporting enums (from the bundle): ``ACTIVE=1``, ``IDLE=2``, ``OFFLINE=3``.
Contact enums: ``INACTIVE=0``, ``ACTIVE=2``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Callable, Dict, Optional

from .client import DGWClient, DGWError, DGWStream
from ..logging.logger import get_logger

logger = get_logger()


class Availability(IntEnum):
    ACTIVE = 1
    IDLE = 2
    OFFLINE = 3


class ContactStatus(IntEnum):
    INACTIVE = 0
    ACTIVE = 2


class PublishType(IntEnum):
    FULL = 1
    INCREMENTAL = 2


class FlowStatus(IntEnum):
    ACCEPTED = 1
    STARTED = 2
    STOPPED = 3


@dataclass
class PresenceConfig:
    app_family: int = 1                 # AppFamily.Facebook
    polling_mode: int = 1               # PollingMode.BuddyListPolling
    app_id: str = "2220391788200892"
    capabilities: str = "10"            # PresenceCapabilityBit: 2 | 8
    publish_encoding: int = 2           # PublishEncoding.Json
    referer: str = "https://www.facebook.com/friends"
    amend_timeout: float = 10.0
    """Seconds to wait for an amendment ack before giving up."""


@dataclass
class PresenceUpdate:
    user_id: str
    status: int
    last_active: Optional[int] = None
    capabilities: Optional[int] = None
    raw: dict = field(default_factory=dict)


def _new_mutation_id() -> str:
    return str(uuid.uuid4())


class PresenceUnifiedClient:
    """Receives contact presence and reports this client's availability."""

    def __init__(
        self,
        client: DGWClient,
        *,
        config: Optional[PresenceConfig] = None,
        on_presence: Optional[Callable[[Dict[str, PresenceUpdate]], None]] = None,
        on_status: Optional[Callable[[int], None]] = None,
        on_termination: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._client = client
        self._config = config or PresenceConfig()
        self._stream: Optional[DGWStream] = None
        self._desired: Availability = Availability.IDLE
        self._presence: Dict[str, PresenceUpdate] = {}
        self._listeners: Dict[str, Callable[[Dict[str, PresenceUpdate]], None]] = {}
        self._on_status = on_status
        self._on_termination = on_termination
        self._auto_report_task: Optional[asyncio.Task] = None
        if on_presence is not None:
            self.register_listener(on_presence)

    # -- stream lifecycle ----------------------------------------------
    async def start(self) -> None:
        # Starting again replaces the previous stream instead of leaking it.
        previous = self._stream
        self._stream = None
        if previous is not None:
            try:
                await previous.cancel()
            except Exception as exc:  # noqa: BLE001 - best-effort replacement
                logger.debug("Presence stream replacement failed: %s", exc)

        body = json.dumps(
            {
                "appFamily": self._config.app_family,
                "pollingMode": self._config.polling_mode,
                "appId": self._config.app_id,
                "presenceReportingRequest": {
                    "capabilities": self._config.capabilities,
                    "mutationId": _new_mutation_id(),
                    "availability": int(self._desired),
                },
                "publishEncoding": self._config.publish_encoding,
            }
        ).encode("utf-8")

        stream = await self._client.open_stream(
            "PresenceUnifiedJSON",
            body,
            referer=self._config.referer,
            on_data=self._handle_presence_data,
            on_flow_status=self._handle_flow_status,
            on_termination=self._handle_termination,
        )
        self._stream = stream

    async def close(self) -> None:
        task = self._auto_report_task
        self._auto_report_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                await stream.cancel()
            except Exception as exc:  # noqa: BLE001 - close is cleanup
                logger.debug("Presence stream close failed: %s", exc)

    # -- reporting ------------------------------------------------------
    async def report_availability(self, availability: Availability) -> bool:
        """Report ACTIVE/IDLE/OFFLINE. Returns whether an ack was accepted."""
        self._desired = availability
        if not self._is_started():
            return False
        amendment = {
            "payload": {
                "presenceReportingAmendment": {
                    "reportingArguments": {
                        "availability": int(availability),
                        "foregrounded": availability == Availability.ACTIVE,
                        "mutationId": _new_mutation_id(),
                        "capabilities": self._config.capabilities,
                    }
                }
            }
        }
        return await self._amend(amendment)

    async def change_active_status(self, enabled: bool) -> bool:
        """Toggle the "active when in foreground" account setting."""
        amendment = {
            "payload": {
                "presenceReportingAmendment": {
                    "reportingArguments": {
                        "makeUserAvailableWhenInForeground": bool(enabled),
                        "mutationId": _new_mutation_id(),
                        "capabilities": self._config.capabilities,
                    }
                }
            }
        }
        return await self._amend(amendment)

    async def _amend(self, payload: dict) -> bool:
        stream = self._stream
        if stream is None:
            return False
        try:
            future = await stream.amend(
                json.dumps(payload).encode("utf-8"), with_ack=True
            )
        except DGWError:
            return False
        if future is None:
            return False
        try:
            return await asyncio.wait_for(
                future, timeout=self._config.amend_timeout
            )
        except asyncio.TimeoutError:
            logger.debug("Presence amendment ack timed out")
            self._cancel_amendment(stream, future)
            return False
        except asyncio.CancelledError:
            self._cancel_amendment(stream, future)
            raise
        except DGWError:
            self._cancel_amendment(stream, future)
            return False

    @staticmethod
    def _cancel_amendment(stream: DGWStream, future: asyncio.Future) -> None:
        cancel = getattr(stream, "cancel_amendment", None)
        if cancel is not None:
            cancel(future)
        elif not future.done():
            future.cancel()

    def _is_started(self) -> bool:
        return (
            self._stream is not None
            and not getattr(self._stream, "_closed", False)
            and self._stream.flow_status == FlowStatus.STARTED
        )

    # -- incoming -------------------------------------------------------
    def _handle_flow_status(self, status: int) -> None:
        if self._on_status is not None:
            self._on_status(status)
        if status == FlowStatus.STARTED:
            # Report the most recent desired availability, like the browser.
            self._schedule_auto_report()

    def _schedule_auto_report(self) -> None:
        previous = self._auto_report_task
        if previous is not None and not previous.done():
            # A restarted stream supersedes the report for the old one.
            previous.cancel()
        task = asyncio.create_task(self._auto_report())
        self._auto_report_task = task
        task.add_done_callback(self._auto_report_done)

    async def _auto_report(self) -> None:
        try:
            await self.report_availability(self._desired)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - background report
            logger.debug("Presence auto-report failed: %s", exc)

    def _auto_report_done(self, task: asyncio.Task) -> None:
        if self._auto_report_task is task:
            self._auto_report_task = None
        if not task.cancelled():
            task.exception()

    def _handle_termination(self, message: str) -> None:
        if self._on_termination is not None:
            self._on_termination(message)

    def _handle_presence_data(self, text: str) -> None:
        try:
            data = json.loads(text)
        except ValueError:
            return
        updates = data.get("presenceUpdates") or []
        publish_type = data.get("publishType")
        if int(publish_type if publish_type is not None else PublishType.INCREMENTAL) == PublishType.FULL:
            self._presence.clear()
        for entry in updates:
            user_id = str(entry.get("userId"))
            status = entry.get("presenceStatus")
            if status is None:
                continue
            self._presence[user_id] = PresenceUpdate(
                user_id=user_id,
                status=int(status),
                last_active=entry.get("lastActiveTimeSeconds"),
                capabilities=entry.get("allCapabilities"),
                raw=entry,
            )
        for listener in list(self._listeners.values()):
            listener(self._presence)

    # -- read API -------------------------------------------------------
    def get_presence_map(self) -> Dict[str, PresenceUpdate]:
        return dict(self._presence)

    def get_status(self, user_id: str) -> Optional[int]:
        update = self._presence.get(str(user_id))
        return update.status if update is not None else None

    def register_listener(
        self, listener: Callable[[Dict[str, PresenceUpdate]], None]
    ) -> Callable[[], None]:
        key = _new_mutation_id()
        self._listeners[key] = listener

        def unsubscribe() -> None:
            self._listeners.pop(key, None)

        return unsubscribe
