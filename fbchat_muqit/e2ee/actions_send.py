"""Outbound E2EE message actions: react, edit, unsend, and read receipts.

The builders in :mod:`fbchat_muqit.e2ee.application.actions` turn an action
model into a ``ConsumerApplication``; this module sends that application over
the E2EE transport, and adds the read-receipt write (which is a stanza, not an
application message).

Routing follows the reference: an action on an **E2EE** message travels as a
Signal-encrypted application message; an action on an ordinary Messenger message
uses Lightspeed (the existing ``Client`` methods).  Use
:func:`transport_for` to pick, or the ``Client`` helpers which do it for you.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Tuple

from ..models.actions import (
    EditAction,
    ReactionAction,
    RevokeAction,
)
from .application.actions import build_consumer_application
from .receive import build_read_receipt

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .send_orchestration import E2EESendOrchestrator, OrchestratedSend

__all__ = [
    "send_reaction",
    "send_reaction_removal",
    "send_edit",
    "send_revoke",
    "mark_read",
]


async def _send_action(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    action,
    *,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    consumer = build_consumer_application(action)
    return await orchestrator.send(
        recipient,
        consumer.SerializeToString(deterministic=True),
        own_jid=own_jid,
        own_devices=own_devices,
        extra_devices=extra_devices,
        bundles=bundles,
    )


async def send_reaction(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    message_id: str,
    emoji: str,
    *,
    thread_id: str | None = None,
    from_me: bool = False,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """React to an E2EE message with ``emoji``.

    ``thread_id`` defaults to the recipient's user id (a 1:1 thread).  ``from_me``
    must match who sent the target message, or the peer applies the reaction to
    the wrong one.
    """
    if not isinstance(emoji, str) or not emoji:
        raise ValueError("emoji must be a non-empty str")
    action = ReactionAction(
        thread_id=thread_id or str(getattr(recipient, "user", recipient)),
        target_message_id=message_id,
        from_me=from_me,
        emoji=emoji,
    )
    return await _send_action(
        orchestrator, recipient, action, own_jid=own_jid,
        own_devices=own_devices, extra_devices=extra_devices, bundles=bundles,
    )


async def send_reaction_removal(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    message_id: str,
    *,
    thread_id: str | None = None,
    from_me: bool = False,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Remove our reaction from an E2EE message (empty ``text`` on the wire)."""
    action = ReactionAction(
        thread_id=thread_id or str(getattr(recipient, "user", recipient)),
        target_message_id=message_id,
        from_me=from_me,
        removed=True,
    )
    return await _send_action(
        orchestrator, recipient, action, own_jid=own_jid,
        own_devices=own_devices, extra_devices=extra_devices, bundles=bundles,
    )


async def send_edit(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    message_id: str,
    new_text: str,
    *,
    thread_id: str | None = None,
    from_me: bool = True,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Replace the text of a message we sent."""
    action = EditAction(
        thread_id=thread_id or str(getattr(recipient, "user", recipient)),
        target_message_id=message_id,
        from_me=from_me,
        new_text=new_text,
    )
    return await _send_action(
        orchestrator, recipient, action, own_jid=own_jid,
        own_devices=own_devices, extra_devices=extra_devices, bundles=bundles,
    )


async def send_revoke(
    orchestrator: "E2EESendOrchestrator",
    recipient,
    message_id: str,
    *,
    thread_id: str | None = None,
    from_me: bool = True,
    own_jid=None,
    own_devices: Tuple = (),
    extra_devices: Tuple = (),
    bundles=None,
) -> "OrchestratedSend":
    """Unsend a message for everyone."""
    action = RevokeAction(
        thread_id=thread_id or str(getattr(recipient, "user", recipient)),
        target_message_id=message_id,
        from_me=from_me,
    )
    return await _send_action(
        orchestrator, recipient, action, own_jid=own_jid,
        own_devices=own_devices, extra_devices=extra_devices, bundles=bundles,
    )


async def mark_read(
    send,
    peer,
    message_ids: Tuple[str, ...] | list[str],
    *,
    read_self: bool = False,
    timestamp: int | None = None,
) -> None:
    """Send a ``<receipt type="read">`` for messages in a 1:1 thread.

    This is the E2EE read receipt: the peer's client shows "seen" from it.  It is
    a one-way stanza on the same stream, so ``send`` is
    ``connection.send``.  ``read_self`` sends ``type="read-self"``, which a
    client with read receipts disabled uses.
    """
    ids = tuple(message_ids)
    node = build_read_receipt(
        peer, ids, timestamp=timestamp, read_self=read_self
    )
    await send(node)
