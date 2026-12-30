"""Async Node request coordinator for one connected Noise transport."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Protocol

from .lifecycle import ConnectionLifecycle, NodeEventKind
from .transport.codec import decode_node, encode
from .transport.node import Node
from .transport.unpack import unpack


class AsyncByteTransport(Protocol):
    async def send(self, plaintext: bytes) -> None: ...
    async def receive(self) -> bytes: ...
    async def close(self) -> None: ...

# ``kind`` is None for a transport exception, or the terminal NodeEventKind
# (STREAM_ERROR / XMLSTREAMEND) when the server ended the stream with a node.
# The handler is synchronous and must not await teardown: it runs on the
# receive path, where awaiting close() would deadlock against this task.
TerminalHandler = Callable[[object, object], None]


class CoordinatorClosedError(RuntimeError):
    """The coordinator cannot accept more requests."""


class EventStreamClosedError(CoordinatorClosedError):
    """The lifecycle event stream has been closed."""


@dataclass(frozen=True, slots=True)
class LifecycleEvent:
    kind: NodeEventKind
    node: Node


class _Pending:
    def __init__(self) -> None:
        self._futures: dict[str, asyncio.Future[Node]] = {}

    def register(self, request_id: str) -> asyncio.Future[Node]:
        if request_id in self._futures:
            raise ValueError(f"request ID already pending: {request_id}")
        future = asyncio.get_running_loop().create_future()
        self._futures[request_id] = future
        return future

    def resolve(self, node: Node) -> bool:
        request_id = node.attributes.get("id")
        if node.tag not in {"iq", "ack"} or not isinstance(request_id, str):
            return False
        future = self._futures.pop(request_id, None)
        if future is None:
            return False
        if not future.done():
            future.set_result(node)
        return True

    def remove(self, request_id: str, future: asyncio.Future[Node]) -> bool:
        """Detach only the exact generation registered under ``request_id``.

        A stale cleanup carrying an older generation's future must never pop a
        newer generation that reused the same request ID, so removal is
        identity-checked rather than keyed by request ID alone.
        """
        if self._futures.get(request_id) is not future:
            return False
        del self._futures[request_id]
        return True

    def pending_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._futures))


@dataclass(slots=True)
class _RequestEntry:
    request_id: str
    future: asyncio.Future[Node]


class CoordinatorState(str, Enum):
    NOT_STARTED = "not_started"
    RUNNING = "running"
    TERMINATED = "terminated"
    CLOSED = "closed"


class AsyncRequestCoordinator:
    """Own one receive loop and async request completion."""

    def __init__(self, transport: AsyncByteTransport, *, unique_id: str = "coordinator-") -> None:
        self.transport = transport
        self.pending = _Pending()
        self.unique_id = unique_id
        self._counter = 0
        self._state = CoordinatorState.NOT_STARTED
        self._receive_task: asyncio.Task[None] | None = None
        self._request_entries: dict[str, _RequestEntry] = {}
        self._send_observer: Callable[[], None] | None = None
        self.lifecycle = ConnectionLifecycle()
        self._events: asyncio.Queue[LifecycleEvent | None] = asyncio.Queue()
        self._event_terminal = False
        self._terminal_handler: Callable[[object, object], None] | None = None
        self._terminal_notified = False

    @property
    def state(self) -> CoordinatorState:
        return self._state

    @property
    def receive_task(self) -> asyncio.Task[None] | None:
        return self._receive_task

    def set_terminal_handler(
        self, handler: Callable[[object, object], None] | None
    ) -> None:
        """Register the owner notified when this coordinator dies on its own.

        Used by :class:`~fbchat_muqit.e2ee.connection.E2EEConnection` to move to
        ``FAILED`` when the receive loop terminates unexpectedly.  Registration
        keeps the dependency one-way (connection -> coordinator); the coordinator
        never imports the connection.
        """
        self._terminal_handler = handler

    def start(self) -> None:
        if self._state is CoordinatorState.RUNNING:
            return
        if self._state is not CoordinatorState.NOT_STARTED:
            raise CoordinatorClosedError("coordinator is terminated")
        self._state = CoordinatorState.RUNNING
        self._receive_task = asyncio.create_task(self._receive_loop())

    def _request_id(self, node: Node) -> tuple[Node, str]:
        request_id = node.attributes.get("id")
        if not isinstance(request_id, str) or not request_id:
            self._counter += 1
            request_id = f"{self.unique_id}{self._counter}"
            node = Node(node.tag, {**node.attributes, "id": request_id}, node.content)
        return node, request_id

    async def request(self, node: Node, *, timeout: float | None = None) -> Node:
        if self._state is CoordinatorState.NOT_STARTED:
            self.start()
        if self._state is not CoordinatorState.RUNNING:
            raise CoordinatorClosedError("coordinator is terminated")
        if not isinstance(node, Node):
            raise TypeError("node must be a Node")
        node, request_id = self._request_id(node)
        future = self.pending.register(request_id)
        entry = _RequestEntry(request_id, future)
        future.add_done_callback(self._retrieve_future_exception)
        self._request_entries[request_id] = entry
        try:
            await self.transport.send(encode(node))
            if self._send_observer is not None:
                self._send_observer()
            if timeout is None:
                return await asyncio.shield(future)
            return await asyncio.wait_for(asyncio.shield(future), timeout)
        finally:
            self._remove_if_current(entry)

    async def next_event(self, *, timeout: float | None = None) -> LifecycleEvent:
        if self._state is CoordinatorState.NOT_STARTED:
            self.start()
        if self._event_terminal and self._events.empty():
            raise EventStreamClosedError("event stream is closed")
        if timeout is None:
            event = await self._events.get()
        else:
            event = await asyncio.wait_for(self._events.get(), timeout)
        if event is None:
            raise EventStreamClosedError("event stream is closed")
        return event

    @staticmethod
    def _retrieve_future_exception(future: asyncio.Future[Node]) -> None:
        if not future.cancelled() and future.exception() is not None:
            future.exception()

    def _remove_if_current(self, entry: _RequestEntry) -> bool:
        if self._request_entries.get(entry.request_id) is not entry:
            return False
        self._request_entries.pop(entry.request_id, None)
        self.pending.remove(entry.request_id, entry.future)
        if entry.future.done() and not entry.future.cancelled():
            entry.future.exception()
        return True

    def _fail_pending(self, error: BaseException) -> None:
        entries = tuple(self._request_entries.values())
        for entry in entries:
            if self._request_entries.get(entry.request_id) is entry:
                self._request_entries.pop(entry.request_id, None)
                if not entry.future.done():
                    entry.future.set_exception(error)
                elif not entry.future.cancelled():
                    entry.future.exception()
                self.pending.remove(entry.request_id, entry.future)

    def _close_event_stream(self) -> None:
        if not self._event_terminal:
            self._event_terminal = True
            self._events.put_nowait(None)

    def _notify_terminal(self, kind, error) -> None:
        """Tell the owner once that this coordinator terminated unexpectedly.

        Deliberately synchronous and non-raising: it runs on the receive path
        after ``_fail_pending``/``_close_event_stream``, so a failing owner
        callback must not mask the terminal state already recorded here.
        """
        if self._terminal_notified:
            return
        self._terminal_notified = True
        handler = self._terminal_handler
        if handler is None:
            return
        try:
            handler(kind, error)
        except Exception:  # noqa: BLE001 - owner callback must not break teardown
            pass

    async def _receive_loop(self) -> None:
        try:
            while self._state is CoordinatorState.RUNNING:
                # unpack() owns the transport flag byte (and zlib), decode_node()
                # owns the node encoding; decode() alone only handles the
                # uncompressed case where the flag byte happens to be 0x00.
                node = decode_node(unpack(await self.transport.receive()))
                if not self.pending.resolve(node):
                    kind = self.lifecycle.observe(node)
                    await self._events.put(LifecycleEvent(kind, node))
                    if kind in (NodeEventKind.STREAM_ERROR, NodeEventKind.XMLSTREAMEND):
                        # The server ended the stream.  Stop reading and report
                        # it: leaving the loop running would keep a dead socket
                        # open and never settle the owner's state.
                        self._state = CoordinatorState.TERMINATED
                        self._fail_pending(
                            CoordinatorClosedError("stream ended by the server")
                        )
                        self._close_event_stream()
                        self._notify_terminal(kind, None)
                        return
        except asyncio.CancelledError:
            # Only close() cancels this task.  That is an intentional shutdown,
            # not a connection failure, so the owner is not notified.
            if self._state is CoordinatorState.RUNNING:
                self._state = CoordinatorState.TERMINATED
                self._fail_pending(asyncio.CancelledError())
                self._close_event_stream()
            raise
        except Exception as error:
            self._state = CoordinatorState.TERMINATED
            self._fail_pending(error)
            self._close_event_stream()
            self._notify_terminal(None, error)

    async def close(self) -> None:
        if self._state is CoordinatorState.CLOSED:
            return
        # A loop that already stopped on its own (TERMINATED) needs no cancel;
        # awaiting it is enough and avoids cancelling a task that is still
        # finishing its own terminal bookkeeping.
        was_running = self._state is CoordinatorState.RUNNING
        self._state = CoordinatorState.CLOSED
        self._close_event_stream()
        entries = tuple(self._request_entries.values())
        self._request_entries.clear()
        for entry in entries:
            self.pending.remove(entry.request_id, entry.future)
            if not entry.future.done():
                entry.future.cancel()
        task = self._receive_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            if was_running:
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.transport.close()


__all__ = [
    "AsyncByteTransport", "AsyncRequestCoordinator", "CoordinatorClosedError",
    "CoordinatorState", "EventStreamClosedError", "LifecycleEvent",
]
