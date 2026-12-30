"""Presence availability stanzas.

Messenger Web sends a **one-way** presence stanza when its connection state
changes; it never waits for a response, which is why ``WAServerRPC`` has no
``presence`` case — the root is only ever transmitted, never received on this
transport.

Evidence (``fbfiles_latest/0JY.js``):

- ``WASmaxPresenceAvailabilityRPC`` (``11913-11930``) builds
  ``smax("presence", {type: OPTIONAL(CUSTOM_STRING, presenceType),
  name: OPTIONAL(CUSTOM_STRING, presenceName)})`` and sends it with
  ``WAComms.castSmaxStanza`` — fire-and-forget, no correlated response.
- ``WACommsInit`` (``12033``) receives ``fullCommsSync`` from its config, and
  the only caller passes ``fullCommsSync: !0`` (``13017``): the gate is
  **hardcoded true**, so this is not a dormant feature.
- ``sendPresenceStatusProtocol({status: "available"})`` runs when the
  connection becomes ``connected`` (``12057``, ``12080``);
  ``{status: "unavailable"}`` runs when it becomes ``disconnected``
  (``12093``).

The same construction exists in the earlier capture (``fbfiles/file_0.js``
``111025``), so it is long-standing behaviour, not a recent addition.
"""
from __future__ import annotations

from .transport.node import Node

#: Presence types the client sends.
AVAILABLE = "available"
UNAVAILABLE = "unavailable"


def build_presence_available(*, name: str | None = None) -> Node:
    """``<presence type="available"/>`` (``name`` is omitted when ``None``)."""
    return _presence(AVAILABLE, name)


def build_presence_unavailable(*, name: str | None = None) -> Node:
    """``<presence type="unavailable"/>``."""
    return _presence(UNAVAILABLE, name)


def _presence(presence_type: str, name: str | None) -> Node:
    attributes: dict[str, object] = {"type": presence_type}
    # WASmaxAttrs.OPTIONAL drops an absent value, so a bare stanza has only type.
    if name is not None:
        if not isinstance(name, str) or not name:
            raise ValueError("presence name must be a non-empty string when given")
        attributes["name"] = name
    return Node("presence", attributes)


async def send_presence(send, *, available: bool, name: str | None = None) -> None:
    """Send one availability stanza through a fire-and-forget seam.

    ``send`` must be the one-way write seam (``E2EEConnection.send``): presence
    is never answered, so routing it through the request path would register a
    waiter that only times out.
    """
    node = build_presence_available(name=name) if available else build_presence_unavailable(name=name)
    await send(node)


__all__ = [
    "AVAILABLE",
    "UNAVAILABLE",
    "build_presence_available",
    "build_presence_unavailable",
    "send_presence",
]
