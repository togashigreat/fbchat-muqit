"""Minimal outbound E2EE orchestration for Messenger.

This module is deliberately thin.  It only *composes* components that already
exist and are independently tested:

    DeviceDirectory        device discovery          (directory/)
    retrieve_device_bundles prekey retrieval          (prekey/retrieval.py)
    E2EESender             Signal encryption + wire  (send.py)
    connection.request     request/response           (connection.py)

Nothing here re-implements protocol, session creation, fanout, or transport
handling.  In particular the device selection performed by
``E2EESender.send`` (skip ``own_jid``, dedupe, own-device DSM) stays exactly
where it is; this layer only prepares its inputs.

Scope for this milestone is send only: no receive, no reconnect, no retry, no
prekey upload, no background tasks.
"""
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from .directory.directory import DeviceDirectory
from .prekey.retrieval import (
    DEFAULT_RETRIEVAL_TIMEOUT,
    bundles_by_address,
    retrieve_device_bundles,
)
from .prekey.protocol import REFERENCE_SERVER_JID
from .send import (
    DEFAULT_SEND_RESPONSE_TIMEOUT,
    E2EESender,
    RequestSeam,
    SendFanoutResult,
    ServerAck,
    signal_address_for_jid,
)
from .signal.keys import PreKeyBundle
from .signal.protocol import SignalAddress
from .store.keystore import KeyStore
from .transport.node import JID, Node


@dataclass(frozen=True, slots=True)
class OrchestratedSend:
    """Outcome of one orchestrated send, with the inputs that produced it."""

    result: SendFanoutResult
    devices: tuple[JID, ...]
    bundles_requested: tuple[JID, ...]
    bundles_retrieved: tuple[SignalAddress, ...]

    @property
    def handed_to_transport(self) -> bool:
        """True only when the message node was written to the transport."""
        return self.result.handed_to_transport

    @property
    def server_ack(self) -> ServerAck | None:
        """The correlated server response, or ``None`` if none was observed."""
        return self.result.server_ack

    @property
    def acknowledged(self) -> bool:
        """True only when a correlated, error-free server response arrived."""
        return self.result.acknowledged

    @property
    def message_id(self) -> str:
        return self.result.message_id


class E2EESendOrchestrator:
    """Discover devices, fetch missing bundles, then hand off to E2EESender.

    ``request`` must be the live ``E2EEConnection.request`` (or an equivalent
    seam).  ``transport`` must be the same ``NoiseWebSocketTransport`` the
    connection owns.

    The default sender is built with ``request=self._request``, so the message
    write is correlated with its server response by the same coordinator that
    already serves discovery and prekey IQs.  A caller-supplied ``sender`` keeps
    whatever seam it was constructed with.

    Error behaviour (no swallowing, no retry):

    - device discovery failure  -> ``DeviceListResponseError`` / ``DeviceListRequestError``
    - prekey retrieval failure  -> ``PreKeyResponseError`` or the transport exception
    - per-device Signal failure -> reported in ``result.devices`` (existing behaviour)
    - transport write failure   -> ``SendTransportError`` (existing behaviour)
    - server error response     -> ``SendRejectedError`` (carries ``.ack``)
    """

    def __init__(
        self,
        *,
        request: RequestSeam,
        keystore: KeyStore,
        transport,
        directory: DeviceDirectory | None = None,
        sender: E2EESender | None = None,
        request_timeout: float = DEFAULT_RETRIEVAL_TIMEOUT,
        send_response_timeout: float = DEFAULT_SEND_RESPONSE_TIMEOUT,
        server_jid: JID = REFERENCE_SERVER_JID,
        ensure_thread: Callable[[JID], Awaitable[object] | object] | None = None,
    ) -> None:
        self._request = request
        self._keystore = keystore
        self._transport = transport
        self._request_timeout = request_timeout
        self._server_jid = server_jid
        self._directory = directory or DeviceDirectory(self._directory_fetch)
        self._sender = sender or E2EESender(
            transport,
            keystore,
            request=self._request,
            response_timeout=send_response_timeout,
            ensure_thread=ensure_thread,
        )

    async def resend_to_device(
        self,
        message_id: str,
        device: JID,
        *,
        bundle: PreKeyBundle | None = None,
    ) -> bool:
        """Answer an inbound retry receipt by resending one message to one device.

        ``bundle`` is the peer's keys from the retry receipt's ``<keys>``.  When
        absent, the session's stored state is used; if there is no session at
        all, a fresh bundle is fetched first.  Returns ``False`` when the
        message is no longer cached (nothing to resend).
        """
        address = signal_address_for_jid(device)
        if bundle is None and await self._keystore.get_session(str(address)) is None:
            retrieved = await retrieve_device_bundles(
                self._request, [device], to=self._server_jid, timeout=self._request_timeout
            )
            for success in retrieved.successes:
                if success.jid == device:
                    bundle = success.bundle
                    break
        return await self._sender.resend_to_device(message_id, device, bundle=bundle)

    def invalidate_devices(self, owner) -> None:
        """Drop cached discovery for ``owner`` after a device-list change.

        Wire this to ``E2EEReceiver(on_device_list_changed=...)``: the receive
        path applies notifications to storage, but this orchestrator keeps its
        own in-memory directory cache, which would otherwise keep selecting the
        pre-notification device set.
        """
        self._directory.clear(owner)

    # -- request plumbing ------------------------------------------------------

    async def _directory_fetch(self, requests: Sequence[Node]) -> tuple[Node, ...]:
        """Adapt ``DeviceDirectory``'s multi-node fetch to single IQs.

        ``build_device_list_requests`` chunks at 15 users, so this may issue
        more than one IQ.  Each one carries the same caller-supplied id, which
        is how the reference sends chunked device queries.
        """
        return tuple(
            [await self._request(node, timeout=self._request_timeout) for node in requests]
        )

    # -- device discovery ------------------------------------------------------

    async def _discover_devices(self, owner: JID) -> tuple[JID, ...]:
        """Return the owner's device JIDs, excluding the bare user JID.

        Always ask the server for the current list instead of trusting the
        previous in-memory observation: a partner can add a device (for
        example Messenger web plus Facebook Lite) and if that change's
        ``fbid:devices`` notification was missed, a cached list would silently
        omit the new device forever.  The reference client fetches devices
        before sending for the same reason.
        """
        results = await self._directory.discover(
            [owner],
            iq_id=f"device-list-{uuid.uuid4().hex}",
            to=self._server_jid,
            refresh=True,
        )
        devices: list[JID] = []
        for observed in results:
            for entry in observed.devices:
                jid = entry.jid(observed.owner)
                if jid not in devices:
                    devices.append(jid)
        return tuple(devices)

    # -- bundle planning -------------------------------------------------------

    async def _needing_bundles(self, jids: Iterable[JID]) -> tuple[JID, ...]:
        """Devices with no stored Signal session.

        Mirrors the condition ``E2EESender`` uses before calling
        ``process_bundle`` (``send.py``: a bundle is only consulted when
        ``get_session`` returns nothing), so we never fetch one unnecessarily.
        """
        needed: list[JID] = []
        for jid in jids:
            address = signal_address_for_jid(jid)
            if await self._keystore.get_session(str(address)) is None:
                needed.append(jid)
        return tuple(needed)

    # -- send ------------------------------------------------------------------

    async def send(
        self,
        recipient: JID,
        consumer_application: bytes,
        *,
        own_jid: JID | None = None,
        own_devices: tuple[JID, ...] = (),
        extra_devices: tuple[JID, ...] = (),
        bundles: Mapping[SignalAddress, PreKeyBundle] | None = None,
        sub_protocol: str = "consumerMessage",
        sub_protocol_version: int = 1,
        quoted=None,
        is_forwarded: bool = False,
        forwarding_score: int | None = None,
        readonly_metadata: str | None = None,
        group_id: str | None = None,
        group_size: int | None = None,
        group_index: int | None = None,
    ) -> OrchestratedSend:
        """Discover, retrieve what is missing, and send one E2EE message.

        ``recipient`` is the bare user JID (``JID(fbid, "msgr")``); device
        fanout comes from discovery.  ``own_devices`` is passed straight to the
        sender, which already handles own-device DSM and skips ``own_jid``.

        ``bundles`` lets a caller supply already-known bundles (tests, or a
        future cache); anything still missing is retrieved.
        """
        devices = await self._discover_devices(recipient)
        devices = (*devices, *extra_devices)

        # The reference always fans out to the sender's own other devices:
        # `prepareMessageNode(..., [to, ownID.ToNonAD()], ...)` discovers both
        # the recipient's and the sender's
        # devices, so every device of the sending account receives a
        # DeviceSentMessage copy.  Without that copy the sender's own clients
        # cannot decrypt the message and display "Message sent before this
        # device was added to this conversation".  Discover them here rather
        # than requiring every caller to pass them.
        if own_jid is not None:
            own_account = JID(own_jid.user, own_jid.server)
            discovered_own = await self._discover_devices(own_account)
            merged = list(own_devices)
            for jid in discovered_own:
                if jid.device == own_jid.device:
                    continue
                if jid not in merged:
                    merged.append(jid)
            own_devices = tuple(merged)

        # Candidates for retrieval mirror the sender's selection: recipient
        # devices plus own devices, never the local device itself.
        candidates: list[JID] = []
        for jid in (*devices, *own_devices):
            if own_jid is not None and jid == own_jid:
                continue
            if jid not in candidates:
                candidates.append(jid)

        supplied = dict(bundles or {})
        missing = tuple(
            jid for jid in await self._needing_bundles(candidates)
            if signal_address_for_jid(jid) not in supplied
        )

        retrieved_addresses: tuple[SignalAddress, ...] = ()
        if missing:
            retrieved = await retrieve_device_bundles(
                self._request,
                missing,
                to=self._server_jid,
                timeout=self._request_timeout,
            )
            retrieved_bundles = bundles_by_address(retrieved)
            supplied.update(retrieved_bundles)
            retrieved_addresses = tuple(retrieved_bundles)

        result = await self._sender.send(
            recipient,
            consumer_application,
            devices=devices,
            own_devices=own_devices,
            bundles=supplied,
            own_jid=own_jid,
            sub_protocol=sub_protocol,
            sub_protocol_version=sub_protocol_version,
            quoted=quoted,
            is_forwarded=is_forwarded,
            forwarding_score=forwarding_score,
            readonly_metadata=readonly_metadata,
            group_id=group_id,
            group_size=group_size,
            group_index=group_index,
        )
        return OrchestratedSend(
            result=result,
            devices=devices,
            bundles_requested=missing,
            bundles_retrieved=retrieved_addresses,
        )


__all__ = ["E2EESendOrchestrator", "OrchestratedSend", "RequestSeam"]
