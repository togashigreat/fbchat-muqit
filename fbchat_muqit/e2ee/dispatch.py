"""Bridge inbound E2EE events onto the canonical event dispatcher.

The receiver returns classified objects; the library dispatches canonical
application models.  Message content, reactions, unsends, edits, receipts and
typing use the same public event types as ordinary Messenger, distinguished by
each model's ``is_e2ee`` flag.  Only outcomes with no ordinary equivalent, such
as decrypt failures, use ``EventType.E2EE_EVENT``.
"""
from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from ..events.dispatcher import EventType
from ..models.deltas.parser import ParsedEvent
from ..models.enums import ChatState, TypingState
from ..models.events import EditEvent, MessageReaction, MessageUnsend
from ..models.message import Message
from ..models.timestamps import DeliveryReceipt, ReadReceipt
from ..models.typing import Typing
from .chatstate import IDLE, RECORDING_AUDIO, TYPING
from .receive import (
    InboundChatState,
    InboundEvent,
    InboundReceipt,
    ReceivedMessage,
    UndecryptableMessage,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..events.dispatcher import EventDispatcher

__all__ = ["EventSink", "parsed_events", "dispatch_inbound"]

EventSink = Callable[..., Awaitable[Any]]

_TYPING_STATES = {
    TYPING: TypingState.STARTED,
    RECORDING_AUDIO: TypingState.STARTED,
    IDLE: TypingState.PAUSED,
}


def _typing_event(event: InboundChatState) -> Typing | None:
    """Translate one inbound ``<chatstate>`` into a canonical typing event."""
    try:
        chat_state = (
            event.state
            if isinstance(event.state, ChatState)
            else ChatState(event.state)
        )
    except (TypeError, ValueError):
        return None
    state = _TYPING_STATES.get(chat_state)
    if state is None:
        return None
    sender = event.participant or event.sender
    return Typing(
        thread_id=event.sender.user,
        sender_id=sender.user,
        state=state,
        timestamp=None,
        is_e2ee=True,
    )


def _action_event(action) -> ParsedEvent | None:
    if isinstance(action, MessageReaction):
        return ParsedEvent(EventType.MESSAGE_REACTION, (action,))
    if isinstance(action, MessageUnsend):
        return ParsedEvent(EventType.MESSAGE_UNSENT, (action,))
    if isinstance(action, EditEvent):
        return ParsedEvent(EventType.MESSAGE_EDITED, (action,))
    return None


def parsed_events(event: InboundEvent) -> tuple[ParsedEvent, ...]:
    """Translate one receiver event into zero or more canonical dispatch events."""
    if isinstance(event, ReceivedMessage):
        values: list[ParsedEvent] = []
        if isinstance(event.model, Message):
            values.append(ParsedEvent(EventType.MESSAGE, (event.model,)))
        action = _action_event(event.action)
        if action is not None:
            values.append(action)
        return tuple(values)
    if isinstance(event, UndecryptableMessage) and event.event is not None:
        return (ParsedEvent(EventType.E2EE_EVENT, (event.event,)),)
    if isinstance(event, InboundReceipt) and event.event is not None:
        if isinstance(event.event, ReadReceipt):
            event_type = EventType.MESSAGE_SEEN
        elif isinstance(event.event, DeliveryReceipt):
            event_type = EventType.MESSAGE_DELIVERED
        else:  # pragma: no cover - defensive
            return ()
        return (ParsedEvent(event_type, (event.event,)),)
    if isinstance(event, InboundChatState):
        typing = _typing_event(event)
        if typing is None:
            return ()
        return (ParsedEvent(EventType.TYPING, (typing,)),)
    return ()


async def dispatch_inbound(
    dispatcher: "EventDispatcher | EventSink", event: InboundEvent
) -> int:
    """Dispatch every event derived from ``event``; return how many were sent."""
    parsed = parsed_events(event)
    method = getattr(dispatcher, "dispatch", None)
    for item in parsed:
        if callable(method):
            await method(item.eventType, *item.args)
        else:
            result = dispatcher(item.eventType, *item.args)  # type: ignore[operator]
            if inspect.isawaitable(result):
                await result
    return len(parsed)
