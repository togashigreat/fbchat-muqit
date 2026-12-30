"""Build the consumer application for an outbound E2EE action.

Three actions travel as Signal-encrypted application messages when the target is
an E2EE message:

===================  =====================================================
Reaction             ``Content.reactionMessage``
Edit                 ``Content.editMessage``
Revoke               ``payload.applicationData.revoke``
===================  =====================================================

The revoke is not on the ``content`` branch at all.  That asymmetry is the
reference's, and it is why the decoder inspects both oneofs.

:func:`transport_for` is the routing decision.  It is a pure function of the
*target's provenance* so it can be asserted without a client, and so no caller
can "helpfully" route an action through E2EE merely because the thread is E2EE.
"""
from __future__ import annotations

import time
from typing import Callable, Literal

from ...models.actions import (
    AnyAction,
    EditAction,
    ReactionAction,
    RevokeAction,
)
from ...models.enums import MessageProvenance
from ..armadillo.proto.waConsumerApplication import WAConsumerApplication_pb2 as consumer_pb
from .keys import build_message_key

__all__ = [
    "ActionTransport",
    "transport_for",
    "build_reaction",
    "build_edit",
    "build_revoke",
    "build_consumer_application",
]

#: Which transport an action must use.
ActionTransport = Literal["e2ee", "lightspeed"]


def transport_for(provenance: MessageProvenance) -> ActionTransport:
    """Decide the transport for an action from the target's provenance.

    ``E2EE`` targets use an E2EE application message; everything else keeps
    using the existing Lightspeed method.  The thread type is deliberately not
    consulted: an ordinary message inside an E2EE conversation is still an
    ordinary message.
    """
    if not isinstance(provenance, MessageProvenance):
        raise TypeError("provenance must be a MessageProvenance")
    return "e2ee" if provenance is MessageProvenance.E2EE else "lightspeed"


def _key(action) -> consumer_pb.MessageKey:
    return build_message_key(
        remote_jid=action.thread_id,
        message_id=action.target_message_id,
        from_me=action.from_me,
    )


def build_reaction(
    action: ReactionAction,
    *,
    timestamp_ms: int | None = None,
    clock: Callable[[], float] = time.time,
) -> consumer_pb.ConsumerApplication:
    """Build a reaction (or reaction removal) consumer application.

    An empty ``text`` is the removal encoding; the model's ``removed`` flag is
    translated here so callers never have to remember that.
    """
    if not isinstance(action, ReactionAction):
        raise TypeError("action must be a ReactionAction")
    value = consumer_pb.ConsumerApplication()
    reaction = value.payload.content.reactionMessage
    reaction.key.CopyFrom(_key(action))
    if not action.removed:
        reaction.text = action.emoji
    reaction.senderTimestampMS = (
        timestamp_ms if timestamp_ms is not None else int(clock() * 1000)
    )
    return value


def build_edit(
    action: EditAction,
    *,
    timestamp_ms: int | None = None,
    clock: Callable[[], float] = time.time,
) -> consumer_pb.ConsumerApplication:
    """Build an edit consumer application.

    The new text goes in ``editMessage.message``, which is a ``MessageText`` —
    the same shape a normal text message uses, so an edited message can carry
    mentions later without a second encoding.
    """
    if not isinstance(action, EditAction):
        raise TypeError("action must be an EditAction")
    value = consumer_pb.ConsumerApplication()
    edit = value.payload.content.editMessage
    edit.key.CopyFrom(_key(action))
    edit.message.text = action.new_text
    edit.timestampMS = timestamp_ms if timestamp_ms is not None else int(clock() * 1000)
    return value


def build_revoke(action: RevokeAction) -> consumer_pb.ConsumerApplication:
    """Build a revoke consumer application.

    Revokes live on ``payload.applicationData``, not ``payload.content``.
    """
    if not isinstance(action, RevokeAction):
        raise TypeError("action must be a RevokeAction")
    value = consumer_pb.ConsumerApplication()
    value.payload.applicationData.revoke.key.CopyFrom(_key(action))
    return value


def build_consumer_application(
    action: AnyAction,
    *,
    timestamp_ms: int | None = None,
    clock: Callable[[], float] = time.time,
) -> consumer_pb.ConsumerApplication:
    """Dispatch to the builder for ``action``'s concrete type."""
    if isinstance(action, ReactionAction):
        return build_reaction(action, timestamp_ms=timestamp_ms, clock=clock)
    if isinstance(action, EditAction):
        return build_edit(action, timestamp_ms=timestamp_ms, clock=clock)
    if isinstance(action, RevokeAction):
        return build_revoke(action)
    raise TypeError(f"unsupported action type: {type(action).__name__}")
