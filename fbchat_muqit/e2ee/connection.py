"""Narrow caller-owned E2EE connection lifecycle wrapper.

``E2EEConnection.connect()`` establishes the Noise handshake and starts the
single request coordinator, leaving the instance in ``NOISE_CONNECTED``.  The
server lifecycle ``success`` is the authentication boundary and is observed by
``activate()``, which then performs the active IQ and enters ``ACTIVE``.

Passing a :class:`~fbchat_muqit.e2ee.device_lifecycle.DeviceLifecycle` to
``activate()`` makes the connection run the device lifecycle itself — signed
prekey rotation, one-time prekey publication, generation expiry and the
one-time peer notification — and supervise its background loop until close.
The connection still owns no key store: the caller builds the driver around
their own store.
"""
from __future__ import annotations

import asyncio
import math
import random
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .device_lifecycle import DeviceLifecycle, LifecycleReport

from .coordinator import AsyncRequestCoordinator, EventStreamClosedError, LifecycleEvent
from .identity.cat import OpaqueCAT
from .presence import build_presence_available, build_presence_unavailable
from .lifecycle import (
    LifecycleState,
    NodeEventKind,
    classify_reference_failure_policy,
    diagnose_failure_node,
)
from .runtime import (
    TRANSPORT_TERMINAL_ERRORS,
    ActiveIQFailure,
    ActiveIQTimeout,
    ConnectionState,
    E2EERuntimeError,
    InvalidConnectionState,
    KeepaliveConfig,
    KeepaliveSupervisor,
    LifecycleFailure,
    LifecycleStreamError,
    LifecycleTimeout,
    TransportClosedFailure,
    build_active_iq,
    validate_iq_response,
)
from .store.keystore import DeviceLoader
from .transport.codec import encode
from .transport.node import JID, Node
from .transport.websocket import (
    MessengerWebSocketConfig,
    NoiseWebSocketTransport,
    WebSocketFactory,
)

# A frozen config instance is safe to reuse as the "keepalive enabled" default.
_DEFAULT_KEEPALIVE = KeepaliveConfig()
_KEEPALIVE_TASK_NAME = "e2ee-keepalive"
_CLOSE_TASK_NAME = "e2ee-close"
_TERMINAL_TASK_NAME = "e2ee-terminal"


def _positive_timeout(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and value > 0
    )


def _retrieve_task_exception(task: asyncio.Task[None]) -> None:
    if not task.cancelled():
        task.exception()


class E2EEConnection:
    """Own one Noise transport plus its single coordinator and keepalive task.

    The caller owns the KeyStore, CAT, authentication, and all higher-level
    sender, receiver, provisioning, and directory components.
    """

    def __init__(
        self,
        transport: NoiseWebSocketTransport,
        coordinator: AsyncRequestCoordinator | None = None,
    ) -> None:
        self._transport = transport
        self._coordinator = coordinator or AsyncRequestCoordinator(transport)
        self._state = ConnectionState.DISCONNECTED
        self._failure: E2EERuntimeError | None = None
        self._failure_event = asyncio.Event()
        self._keepalive_task: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._terminal_task: asyncio.Task[None] | None = None
        self._activation_lock = asyncio.Lock()
        self._closed = False
        # Automatic device lifecycle (opt-in via activate(lifecycle=...)).
        self._lifecycle = None
        self._lifecycle_report = None
        # True only after we have told the server we are available.  Closing a
        # connection that never announced presence must stay silent, matching
        # the client (which only sends `unavailable` after being connected).
        self._presence_announced = False
        # The coordinator owns the only reader; it reports here when that reader
        # dies on its own, so the connection never observes a healthy state over
        # a dead stream.  One-way dependency: connection -> coordinator.
        register = getattr(self._coordinator, "set_terminal_handler", None)
        if register is not None:
            register(self._on_coordinator_terminal)

    @classmethod
    async def connect(
        cls,
        *,
        keystore: DeviceLoader,
        facebook_user_id: str | int,
        cat: OpaqueCAT,
        browser_user_agent: str,
        websocket_factory: WebSocketFactory,
        config: MessengerWebSocketConfig | None = None,
        now: int | None = None,
        ephemeral_private_key: bytes | None = None,
        verify_certificate: Callable[[bytes, bytes], None] | None = None,
    ) -> "E2EEConnection":
        transport = await NoiseWebSocketTransport.connect(
            keystore=keystore,
            facebook_user_id=facebook_user_id,
            cat=cat,
            browser_user_agent=browser_user_agent,
            websocket_factory=websocket_factory,
            config=config,
            now=now,
            ephemeral_private_key=ephemeral_private_key,
            verify_certificate=verify_certificate,
        )
        try:
            coordinator = AsyncRequestCoordinator(transport)
            # Register the owner before the reader starts so a stream that dies
            # immediately still propagates a terminal state.
            connection = cls(transport, coordinator)
            connection._state = ConnectionState.NOISE_CONNECTED
            coordinator.start()
        except BaseException:
            await transport.close()
            raise
        return connection

    @property
    def transport(self) -> NoiseWebSocketTransport:
        return self._transport

    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def is_active(self) -> bool:
        return self._state is ConnectionState.ACTIVE

    @property
    def lifecycle_report(self) -> "LifecycleReport | None":
        """Outcome of the last automatic lifecycle pass, when one ran.

        ``None`` until ``activate(lifecycle=...)`` has completed its startup
        sequence.  A failed step appears in ``failures`` rather than raising.
        """
        return self._lifecycle_report

    @property
    def failure(self) -> E2EERuntimeError | None:
        return self._failure

    @property
    def failure_event(self) -> asyncio.Event:
        return self._failure_event

    async def request(self, node: Node, *, timeout: float | None = None) -> Node:
        if self._closed or self._state in {ConnectionState.FAILED, ConnectionState.CLOSED}:
            raise TransportClosedFailure("connection is not usable")
        return await self._coordinator.request(node, timeout=timeout)

    async def send(self, node: Node) -> None:
        """Write one node without waiting for a correlated response.

        This is the seam for one-way protocol writes — delivery receipts and
        node acknowledgements — which the server never answers.  It deliberately
        does **not** go through ``request()``: that would register a response
        waiter and block until the timeout for every message received.

        No waiter is registered and no response is awaited.  The transport's own
        write lock still serialises the frame, and write failures propagate.
        """
        if self._closed or self._state in {ConnectionState.FAILED, ConnectionState.CLOSED}:
            raise TransportClosedFailure("connection is not usable")
        if not isinstance(node, Node):
            raise TypeError("node must be a Node")
        await self._transport.send(encode(node))

    async def next_event(self, *, timeout: float | None = None) -> LifecycleEvent:
        return await self._coordinator.next_event(timeout=timeout)

    async def activate(
        self,
        *,
        lifecycle_timeout: float = 30.0,
        active_iq_timeout: float = 10.0,
        keepalive: KeepaliveConfig | None = _DEFAULT_KEEPALIVE,
        server_jid: JID | None = None,
        rng: random.Random | None = None,
        lifecycle: "DeviceLifecycle | None" = None,
        presence: bool = True,
    ) -> None:
        """Wait for server lifecycle success, send the active IQ, go ACTIVE.

        ``activate()`` is the lifecycle-event owner for this connection: do not
        run a concurrent ``next_event()`` consumer and then rely on it seeing
        the same terminal event.  If success was already observed (even by
        another consumer), the coordinator's authenticated lifecycle state is
        used as the authoritative fallback.

        **Automatic device lifecycle.**  Pass a
        :class:`~fbchat_muqit.e2ee.device_lifecycle.DeviceLifecycle` and this
        connection runs its startup sequence (rotate the signed prekey if due,
        publish one-time prekeys, expire old generations, notify peers once) as
        soon as it is ACTIVE, then supervises the driver's long-interval
        background loop until :meth:`close`.  The driver never raises, so a
        failed prekey upload cannot take the connection down; the outcome is
        available from :attr:`lifecycle_report`.

        The connection does not own the key store: the caller builds the driver
        around their own store and hands it over here.

        Raises a structured :class:`E2EERuntimeError` on failure after moving
        the connection to ``FAILED`` and closing resources.  No recovery is
        attempted.
        """
        if self._state is not ConnectionState.NOISE_CONNECTED:
            raise InvalidConnectionState("activate requires NOISE_CONNECTED state")
        if not _positive_timeout(lifecycle_timeout):
            raise ValueError("lifecycle_timeout must be finite and positive")
        if not _positive_timeout(active_iq_timeout):
            raise ValueError("active_iq_timeout must be finite and positive")
        async with self._activation_lock:
            if self._state is not ConnectionState.NOISE_CONNECTED:
                raise InvalidConnectionState("activate requires NOISE_CONNECTED state")
            try:
                if self._coordinator.lifecycle.state is LifecycleState.AUTHENTICATED:
                    self._state = ConnectionState.AUTHENTICATED
                else:
                    await self._wait_for_lifecycle(float(lifecycle_timeout))
                    self._state = ConnectionState.AUTHENTICATED
                await self._send_active_iq(float(active_iq_timeout), server_jid)
                self._state = ConnectionState.ACTIVE
                if presence:
                    # The client sends this unconditionally once connected
                    # (`WACommsInit`, fullCommsSync hardcoded true).  One-way:
                    # never awaited for a response.
                    await self._send_presence(available=True)
                    self._presence_announced = True
                if keepalive is not None:
                    self._start_keepalive(keepalive, rng)
                if lifecycle is not None:
                    await self._start_lifecycle(lifecycle)
            except asyncio.CancelledError:
                await self.close()
                raise
            except E2EERuntimeError as exc:
                await self._fail(exc)
                raise
            except Exception as exc:
                failure = ActiveIQFailure("active IQ failed")
                failure.__cause__ = exc
                await self._fail(failure)
                raise failure from exc

    async def _wait_for_lifecycle(self, timeout: float) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                if self._coordinator.lifecycle.state is LifecycleState.AUTHENTICATED:
                    return
                raise LifecycleTimeout("lifecycle success was not observed")
            try:
                event = await self._coordinator.next_event(timeout=remaining)
            except asyncio.TimeoutError as exc:
                # A competing next_event() consumer may have taken SUCCESS from
                # the shared queue.  The coordinator's observed lifecycle state
                # is the authoritative record that success was seen.
                if self._coordinator.lifecycle.state is LifecycleState.AUTHENTICATED:
                    return
                failure = LifecycleTimeout("lifecycle success was not observed")
                failure.__cause__ = exc
                raise failure from exc
            except EventStreamClosedError as exc:
                raise self._transport_closed(exc) from exc
            except TRANSPORT_TERMINAL_ERRORS as exc:
                raise self._transport_closed(exc) from exc
            if event.kind in {NodeEventKind.UNKNOWN, NodeEventKind.IQ_RESPONSE}:
                continue
            if event.kind is NodeEventKind.SUCCESS:
                return
            if event.kind is NodeEventKind.FAILURE:
                diagnostic = diagnose_failure_node(event.node)
                policy = classify_reference_failure_policy(diagnostic)
                raise LifecycleFailure(diagnostic, policy)
            if event.kind in {NodeEventKind.STREAM_ERROR, NodeEventKind.XMLSTREAMEND}:
                raise LifecycleStreamError(event.kind)
            raise LifecycleStreamError(event.kind)

    async def _send_active_iq(self, timeout: float, server_jid: JID | None) -> None:
        node = build_active_iq(**({} if server_jid is None else {"server_jid": server_jid}))
        try:
            response = await self.request(node, timeout=timeout)
        except asyncio.TimeoutError as exc:
            failure = ActiveIQTimeout("active IQ timed out")
            failure.__cause__ = exc
            raise failure from exc
        except TRANSPORT_TERMINAL_ERRORS as exc:
            raise self._transport_closed(exc) from exc
        except Exception as exc:
            failure = ActiveIQFailure("active IQ failed")
            failure.__cause__ = exc
            raise failure from exc
        validate_iq_response(response)

    async def ensure_presence(self) -> None:
        """Announce availability if this connection has not done so yet.

        Chatstate delivery depends on it: the server drops typing stanzas from
        a connection that never announced presence.  Best-effort and idempotent
        — a failed announcement must not fail the caller.
        """
        if self._presence_announced:
            return
        if self._closed or self._state in {
            ConnectionState.FAILED, ConnectionState.CLOSED
        }:
            return
        await self._send_presence(available=True)
        self._presence_announced = True

    async def _send_presence(self, *, available: bool) -> None:
        """Best-effort one-way availability write; never fails the connection.

        Presence is informational: losing it degrades the visible online status,
        which must not tear down a working E2EE session.
        """
        try:
            await self._transport.send(encode(
                build_presence_available() if available else build_presence_unavailable()
            ))
        except Exception:  # noqa: BLE001 - presence is not load-bearing
            pass

    async def _start_lifecycle(self, lifecycle: "DeviceLifecycle") -> None:
        """Run the driver's startup sequence, then supervise its background loop.

        ``DeviceLifecycle.on_connected`` is documented never to raise: each step
        is independent and a failure is recorded in the report.  If it somehow
        does raise, the connection is not failed — an unmaintained prekey pool
        is a degraded state, not a transport failure.
        """
        self._lifecycle = lifecycle
        try:
            self._lifecycle_report = await lifecycle.on_connected()
        except Exception as exc:  # noqa: BLE001 - never fail the connection here
            report = getattr(self, "_lifecycle_report", None)
            if report is None:
                from .device_lifecycle import LifecycleReport

                report = LifecycleReport()
                self._lifecycle_report = report
            report.note("on_connected", exc)
        lifecycle.start()

    def _start_keepalive(self, config: KeepaliveConfig, rng: random.Random | None) -> None:
        supervisor = KeepaliveSupervisor(
            self.request,
            lambda: self._state is ConnectionState.ACTIVE,
            self._handle_keepalive_failure,
            config=config,
            rng=rng,
        )
        self._keepalive_task = asyncio.create_task(supervisor.run(), name=_KEEPALIVE_TASK_NAME)
        self._keepalive_task.add_done_callback(_retrieve_task_exception)

    async def _handle_keepalive_failure(self, error: E2EERuntimeError) -> None:
        if self._closed or self._state is not ConnectionState.ACTIVE:
            return
        await self._fail(error)

    def _record_failure(self, error: E2EERuntimeError) -> bool:
        """Move to ``FAILED`` exactly once.

        Returns True only for the call that performed the transition.  The
        state is set synchronously so an observer never sees a live connection
        after the failure is known; :attr:`failure_event` is published only
        once teardown has finished, so waiting on it implies resources are
        released.
        """
        if self._closed or self._state in {ConnectionState.FAILED, ConnectionState.CLOSED}:
            return False
        self._failure = error
        self._state = ConnectionState.FAILED
        return True

    async def _fail(self, error: E2EERuntimeError) -> None:
        # close() is idempotent and joins any teardown another path started, so
        # a caller racing the terminal handler still leaves a closed connection.
        self._record_failure(error)
        try:
            await self.close()
        except Exception:
            # Cleanup errors must not mask the primary runtime failure.
            pass
        finally:
            self._failure_event.set()

    def _on_coordinator_terminal(self, kind: object, error: BaseException | None) -> None:
        """Handle the coordinator's receive loop dying on its own (F1).

        Called synchronously from the receive path, so it must not await
        teardown: ``close()`` waits for that very task.  State is recorded here;
        resource teardown runs in a one-shot task scheduled after it.

        Intentional close cancels the receive task, which the coordinator does
        not classify as terminal, so a normal shutdown never reaches here.
        """
        if kind is None:
            failure: E2EERuntimeError = self._transport_closed(
                error if error is not None else TransportClosedFailure("transport closed")
            )
        else:
            failure = LifecycleStreamError(kind)
        if not self._record_failure(failure):
            return
        if self._terminal_task is None:
            self._terminal_task = asyncio.create_task(
                self._finish_terminal(), name=_TERMINAL_TASK_NAME
            )
            self._terminal_task.add_done_callback(_retrieve_task_exception)

    async def _finish_terminal(self) -> None:
        try:
            await self.close()
        except Exception:
            # Cleanup errors must not mask the primary runtime failure.
            pass
        finally:
            self._failure_event.set()

    @staticmethod
    def _transport_closed(error: BaseException) -> TransportClosedFailure:
        failure = TransportClosedFailure("transport closed")
        failure.__cause__ = error
        return failure

    def _set_request_send_observer(self, observer: Callable[[], None] | None) -> None:
        self._coordinator._send_observer = observer

    @property
    def _request_coordinator(self) -> AsyncRequestCoordinator:
        """Transitional internal seam for callers migrating to request()."""
        return self._coordinator

    async def close(self) -> None:
        """Stop keepalive, close the coordinator, then the transport; idempotent.

        Cleanup runs in one internal task that is shielded from caller
        cancellation, so a cancelled ``close()`` cannot leave the transport
        open; a later ``close()`` awaits the same task.
        """
        task = self._close_task
        if task is None:
            self._closed = True
            task = asyncio.create_task(self._close_impl(asyncio.current_task()), name=_CLOSE_TASK_NAME)
            self._close_task = task
            task.add_done_callback(_retrieve_task_exception)
        await asyncio.shield(task)

    async def _close_impl(self, initiator: asyncio.Task[None] | None) -> None:
        if self._presence_announced and self._state not in {
            ConnectionState.CLOSED, ConnectionState.FAILED,
        }:
            # Tell the server we are going away, so peers see the offline
            # transition (the client sends `unavailable` on disconnect).
            # Best-effort: never blocks or fails the close.  Guarded on
            # _presence_announced rather than _closed, because close() sets that
            # flag before this shielded task runs.
            self._presence_announced = False
            await self._send_presence(available=False)
        self._closed = True
        lifecycle, self._lifecycle = self._lifecycle, None
        if lifecycle is not None:
            try:
                await lifecycle.stop()
            except Exception:  # noqa: BLE001 - close must not fail on cleanup
                pass
        keepalive = self._keepalive_task
        self._keepalive_task = None
        if (
            keepalive is not None
            and keepalive is not initiator
            and keepalive is not asyncio.current_task()
            and not keepalive.done()
        ):
            keepalive.cancel()
            try:
                await keepalive
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        try:
            await self._coordinator.close()
        finally:
            if self._state is not ConnectionState.FAILED:
                self._state = ConnectionState.CLOSED

    async def __aenter__(self) -> "E2EEConnection":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.close()


__all__ = ["E2EEConnection"]