"""Chat state (typing indicator) stanzas.

Unlike presence, ``chatstate`` is **both** sent and received, and it *is* a root
case in ``WAServerRPC`` (``0JY.js:51316`` → ``WACreateHandleChatState``).

Evidence (``fbfiles_latest/0JY.js``):

Outgoing — ``WASendChatStateProtocol`` (``89881-89910``) builds::

    <chatstate to="<jid>"><composing media="audio"/></chatstate>   recording_audio
    <chatstate to="<jid>"><composing/></chatstate>                 typing
    <chatstate to="<jid>"><paused/></chatstate>                    idle

and sends it with ``castSmaxStanza`` (one-way).

Incoming — ``WASmaxChatstateServerNotificationRPC`` (``17690-17790``) parses a
``<chatstate from="<userJid>" [participant="<lidUserJid>"]>`` with a
``<composing media="audio"?/>`` or ``<paused/>`` child, and
``WAHandleChatStateProtocol.parseChatStatus`` (``17668-17685``) maps it to
``"idle"``, ``"recording_audio"`` or ``"typing"``.  ``WACreateHandleChatState``
resolves ``NO_ACK``: the client does **not** acknowledge a chatstate stanza.
"""
from __future__ import annotations

from ..models.enums import ChatState
from .transport.node import JID, Node

# Backwards-compatible aliases for the enum members.
TYPING = ChatState.TYPING
IDLE = ChatState.IDLE
RECORDING_AUDIO = ChatState.RECORDING_AUDIO

_STATES = frozenset(ChatState)


def _coerce_chat_state(state: ChatState | str) -> ChatState:
    if isinstance(state, ChatState):
        return state
    if isinstance(state, str):
        try:
            return ChatState(state.strip().lower())
        except ValueError:
            pass
    raise ValueError(f"chatstate must be one of {sorted(s.value for s in ChatState)}, got {state!r}")


def build_chatstate(to: JID, state: ChatState | str) -> Node:
    """Build the outgoing ``<chatstate>`` for ``state`` addressed to ``to``.

    ``state`` should be a :class:`~fbchat_muqit.models.enums.ChatState`;
    legacy string values are coerced for compatibility.
    """
    if not isinstance(to, JID) or not to.user:
        raise ValueError("chatstate target must be a non-empty JID")
    state = _coerce_chat_state(state)
    if state is ChatState.IDLE:
        child = Node("paused")
    elif state is ChatState.RECORDING_AUDIO:
        child = Node("composing", {"media": "audio"})
    else:
        child = Node("composing")
    return Node("chatstate", {"to": to}, [child])


def parse_chatstate(node: Node) -> tuple[ChatState, JID, JID | None] | None:
    """Parse an inbound ``<chatstate>`` into ``(state, from, participant)``.

    Returns ``None`` when the node is not a chatstate stanza or carries neither
    a ``<composing>`` nor a ``<paused>`` child (the client rejects the same
    shape with an exhaustive-mixin error).
    """
    if not isinstance(node, Node) or node.tag != "chatstate":
        return None
    sender = node.attributes.get("from")
    if not isinstance(sender, JID) or not sender.user:
        return None
    participant = node.attributes.get("participant")
    if not isinstance(participant, JID):
        participant = None
    children = node.content if isinstance(node.content, list) else []
    for child in children:
        if not isinstance(child, Node):
            continue
        if child.tag == "paused":
            return ChatState.IDLE, sender, participant
        if child.tag == "composing":
            media = child.attributes.get("media")
            return (
                ChatState.RECORDING_AUDIO if media == "audio" else ChatState.TYPING,
                sender,
                participant,
            )
    return None


__all__ = [
    "IDLE",
    "RECORDING_AUDIO",
    "TYPING",
    "build_chatstate",
    "parse_chatstate",
]
