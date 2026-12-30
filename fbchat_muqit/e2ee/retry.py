"""Inbound retry-receipt parsing and the resend policy.

A peer that cannot decrypt one of our messages answers with a retry receipt
naming the message and carrying its current key bundle::

    <receipt type="retry" id="<message id>" from="<device JID>" retry="<n>" t="…">
      <registration>…</registration>
      <keys>
        <type/> <identity/> <key><id/><value/></key>
        <skey><id/><value/><signature/></skey> <device-identity/>
      </keys>
    </receipt>

The sender re-encrypts the named message for the requesting device and
resends it (the browser client parses the same shape in
``WATransformToRetryReceipt`` and enqueues ``MAWHandleIndividualRetryReceipt``).
The ``<keys>`` bundle lets the sender rebuild a session without a server fetch,
which is what makes the resend work when the old session is what broke.

This module is parsing only.  The resend itself lives in
:meth:`fbchat_muqit.e2ee.send.E2EESender.resend_to_device`, driven by the
session receive loop.
"""
from __future__ import annotations

from dataclasses import dataclass

from .prekey.protocol import (
    WIRE_PUBLIC_KEY_SIZE,
    WIRE_REGISTRATION_ID_SIZE,
    WIRE_SIGNATURE_SIZE,
)
from .signal import curve
from .signal.keys import PreKeyBundle
from .transport.node import JID, Node

#: The retry cap: after this many retry requests for one
#: message the sender stops re-encrypting.  A peer that still cannot decrypt is
#: not going to succeed on a sixth attempt, and the cap stops a loop between
#: two clients that both think the other is broken.
MAX_RETRY_COUNT = 5


@dataclass(frozen=True, slots=True)
class RetryReceipt:
    """One parsed ``<receipt type="retry">``."""

    message_id: str
    """The id of *our* message the peer could not decrypt."""

    sender: JID | None
    """The device asking for a resend (the receipt's ``from``)."""

    retry_count: int
    """How many times this message has already been retried (``retry`` attr)."""

    registration_id: int | None
    """The peer device's registration id, when the receipt carried it."""

    bundle: PreKeyBundle | None
    """The peer's current keys, when the receipt carried a usable ``<keys>``.

    Present means the sender can rebuild the session directly instead of
    fetching a bundle from the server.
    """


def _children(node: Node) -> list[Node]:
    if isinstance(node.content, list):
        return [child for child in node.content if isinstance(child, Node)]
    return []


def _one(node: Node, tag: str) -> Node | None:
    matches = [child for child in _children(node) if child.tag == tag]
    return matches[0] if matches else None


def _bytes(node: Node, tag: str, size: int) -> bytes | None:
    child = _one(node, tag)
    if child is None:
        return None
    value = child.content
    if isinstance(value, bytearray):
        value = bytes(value)
    if not isinstance(value, bytes) or len(value) != size:
        return None
    return value


def _key_id(node: Node) -> int | None:
    child = _one(node, "id")
    if child is None:
        return None
    value = child.content
    if isinstance(value, bytearray):
        value = bytes(value)
    if not isinstance(value, bytes) or not value or len(value) > 4:
        return None
    return int.from_bytes(value, "big")


def _int_attr(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdecimal():
        return int(value)
    return None


def _parse_bundle(sender: JID, registration: bytes, keys: Node) -> PreKeyBundle | None:
    """Build the peer's :class:`PreKeyBundle` from a retry receipt ``<keys>``.

    Mirrors the server bundle layout: identity, one-time
    ``<key>`` (optional), and ``<skey>`` with its signature.  Returns ``None``
    when a required piece is missing or malformed rather than raising, so a
    damaged receipt degrades to "fetch a fresh bundle" instead of failing the
    receive loop.
    """
    identity = _bytes(keys, "identity", WIRE_PUBLIC_KEY_SIZE)
    skey = _one(keys, "skey")
    if identity is None or skey is None:
        return None
    signed_id = _key_id(skey)
    signed_value = _bytes(skey, "value", WIRE_PUBLIC_KEY_SIZE)
    signature = _bytes(skey, "signature", WIRE_SIGNATURE_SIZE)
    if signed_id is None or signed_value is None or signature is None:
        return None
    key = _one(keys, "key")
    prekey_id = _key_id(key) if key is not None else None
    prekey_raw = _bytes(key, "value", WIRE_PUBLIC_KEY_SIZE) if key is not None else None
    if key is not None and (prekey_id is None or prekey_raw is None):
        return None
    # ``PreKeyBundle`` stores the internal 33-byte (0x05-prefixed) form.
    prekey_value = curve.serialize_public(prekey_raw) if prekey_raw is not None else None
    return PreKeyBundle(
        int.from_bytes(registration, "big"),
        sender.device,
        prekey_id,
        signed_id,
        prekey_value,
        curve.serialize_public(signed_value),
        signature,
        curve.serialize_public(identity),
    )


def parse_retry_receipt(node: Node) -> RetryReceipt | None:
    """Parse a ``<receipt type="retry">`` node, or ``None`` for any other node.

    A receipt missing its message id or sender is not actionable and yields
    ``None``; the caller keeps classifying it as an ordinary ``InboundReceipt``.
    """
    if not isinstance(node, Node) or node.tag != "receipt":
        return None
    if node.attributes.get("type") != "retry":
        return None
    retry_node = _one(node, "retry")
    message_id = node.attributes.get("id")
    if not isinstance(message_id, str) or not message_id:
        if retry_node is not None:
            candidate = retry_node.attributes.get("id")
            if isinstance(candidate, str) and candidate:
                message_id = candidate
        if not isinstance(message_id, str) or not message_id:
            return None
    sender = node.attributes.get("from")
    if not isinstance(sender, JID):
        return None

    retry_count = 0
    if retry_node is not None:
        retry_count = _int_attr(retry_node.attributes.get("count")) or 0
    if not retry_count:
        retry_count = _int_attr(node.attributes.get("retry")) or 0
    registration = _bytes(node, "registration", WIRE_REGISTRATION_ID_SIZE)
    keys_node = _one(node, "keys")
    bundle = None
    if keys_node is not None and registration is not None:
        bundle = _parse_bundle(sender, registration, keys_node)

    return RetryReceipt(
        message_id=message_id,
        sender=sender,
        retry_count=retry_count,
        registration_id=int.from_bytes(registration, "big") if registration else None,
        bundle=bundle,
    )


__all__ = ["MAX_RETRY_COUNT", "RetryReceipt", "parse_retry_receipt"]
