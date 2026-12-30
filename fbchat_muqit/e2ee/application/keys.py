"""``WACommon.MessageKey`` construction.

Actions (reaction, edit, revoke) and quoted references all name their target
with a ``MessageKey``.  The four fields have different meanings for a message we
sent and one we received, and getting ``fromMe`` wrong makes a peer apply the
action to the wrong message, so construction lives in one place instead of being
inlined at each call site.

The reference field meanings (`waCommon/WACommon.proto`):

======================  =====================================================
``remoteJID``           the conversation: the peer for a one-to-one thread.
``fromMe``              ``true`` when *we* sent the target message.
``ID``                  the target message id.
``participant``         the sender's JID inside a multi-party thread; unset in
                        a one-to-one thread.
======================  =====================================================

Messenger E2EE is one-to-one in this client, so ``participant`` is written only
when a caller supplies it (quoted references carry their author).
"""
from __future__ import annotations

from typing import Optional

from ...models.message import Message
from ..armadillo.proto.waCommon import WACommon_pb2 as common_pb

__all__ = ["build_message_key", "received_message_key"]


def build_message_key(
    *,
    remote_jid: str,
    message_id: str,
    from_me: bool,
    participant: Optional[str] = None,
) -> common_pb.MessageKey:
    """Build a ``MessageKey`` naming one message.

    Every field is set explicitly except ``participant``, which is only written
    when supplied.  Presence matters: an empty ``participant`` is not the same
    wire value as an absent one, and a DM must omit it.
    """
    if not isinstance(remote_jid, str) or not remote_jid:
        raise ValueError("remote_jid must be a non-empty str")
    if not isinstance(message_id, str) or not message_id:
        raise ValueError("message_id must be a non-empty str")
    if not isinstance(from_me, bool):
        raise TypeError("from_me must be a bool")
    if participant is not None and (not isinstance(participant, str) or not participant):
        raise ValueError("participant must be a non-empty str or None")
    key = common_pb.MessageKey()
    key.remoteJID = remote_jid
    key.fromMe = from_me
    key.ID = message_id
    if participant is not None:
        key.participant = participant
    return key


def received_message_key(message: Message) -> common_pb.MessageKey:
    """Build the key for an encrypted message this client received.

    ``fromMe`` is ``False`` because a received E2EE message always describes
    content that arrived from the peer.
    """
    if not isinstance(message, Message) or not message.is_e2ee:
        raise TypeError("message must be an E2EE Message")
    return build_message_key(
        remote_jid=message.thread_id,
        message_id=message.id,
        from_me=False,
    )
