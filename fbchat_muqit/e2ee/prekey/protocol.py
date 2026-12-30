"""Pure Messenger/WhatsApp-compatible prekey protocol primitives.

Scope
-----
Every node shape here mirrors the WhatsApp prekey IQs:

* the server prekey count query
* the prekey upload batch
* the prekey fetch query
* the node ⇄ key conversions

That makes these builders **WhatsApp reference-compatible**.  It
does **not** prove Messenger accepts them: no Messenger-specific source
constructs a count or upload IQ.  Do not treat agreement with the reference
as Messenger confirmation.

Wire encoding invariants (reference-confirmed):

* public key values are **32 raw bytes**, no ``0x05`` prefix;
* prekey ids are **3 bytes**, big-endian;
* registration id is **4 bytes**, big-endian;
* signatures are **64 raw bytes**;
* ``<key>`` carries a one-time prekey, ``<skey>`` carries the signed prekey.

Child order below follows the reference serializer.  Nothing in the reference
proves a server *requires* that order, so it is described as reference
serializer order rather than protocol-significant.
"""
from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ..signal import curve, keys
from ..signal.protocol import SignalAddress
from ..transport import JID, Node
from .errors import PreKeyRequestError, PreKeyResponseError
from .model import PreKeyFailure, PreKeyResult, PreKeySuccess

PREKEY_NAMESPACE = "encrypt"
MESSENGER_SERVER = "msgr"

#: Server JID used by every reference prekey IQ.
REFERENCE_SERVER_JID = JID("", "s.whatsapp.net")

#: Public keys travel as 32 raw bytes on the wire.
WIRE_PUBLIC_KEY_SIZE = curve.KEY_SIZE
#: Signatures travel as 64 raw bytes.
WIRE_SIGNATURE_SIZE = curve.SIGNATURE_SIZE
#: Prekey ids travel as 3 big-endian bytes.
WIRE_PREKEY_ID_SIZE = 3
#: Registration ids travel as 4 big-endian bytes.
WIRE_REGISTRATION_ID_SIZE = 4

MAX_PREKEY_ID = 0xFFFFFF


# -- wire helpers ---------------------------------------------------------------


def _children(node: Node, *, error_type=PreKeyResponseError) -> list[Node]:
    if node.content is None:
        return []
    if not isinstance(node.content, list):
        raise error_type("node content must be a child list", node=node)
    return [x for x in node.content if isinstance(x, Node)]


def _one(node: Node, tag: str) -> Node | None:
    return next((x for x in _children(node) if x.tag == tag), None)


def _bytes(node: Node, tag: str, size: int) -> bytes:
    child = _one(node, tag)
    if child is None or not isinstance(child.content, bytes) or len(child.content) != size:
        raise PreKeyResponseError(f"invalid {tag} in prekey response", node=node)
    return child.content


def _key_id(node: Node) -> int:
    raw = _bytes(node, "id", WIRE_PREKEY_ID_SIZE)
    return int.from_bytes(raw, "big")


def _key_value(node: Node) -> bytes:
    """Read a wire public key and return the internal 33-byte form.

    The wire value is exactly 32 bytes; the ``0x05`` DjbType prefix exists
    only in the Signal object representation, so it is added here rather than
    accepted from the peer.
    """
    raw = _bytes(node, "value", WIRE_PUBLIC_KEY_SIZE)
    return curve.serialize_public(raw)


def _encode_prekey_id(prekey_id: int) -> bytes:
    """One-time prekey ids: 1..0xFFFFFF.

    0 is excluded because the Signal prekey message cannot distinguish it from
    "no one-time prekey".
    """
    if isinstance(prekey_id, bool) or not isinstance(prekey_id, int):
        raise PreKeyRequestError("prekey id must be an integer")
    if not 1 <= prekey_id <= MAX_PREKEY_ID:
        raise PreKeyRequestError(f"prekey id out of range: {prekey_id}")
    return prekey_id.to_bytes(WIRE_PREKEY_ID_SIZE, "big")


def _encode_signed_prekey_id(signed_prekey_id: int) -> bytes:
    """Signed prekey ids: 0..0xFFFFFF.

    The reference reserves 0 for a last-resort key (``GenerateLastResortKey``),
    which this implementation does not use, but the encoding range itself is
    unchanged from the reference.
    """
    if isinstance(signed_prekey_id, bool) or not isinstance(signed_prekey_id, int):
        raise PreKeyRequestError("signed prekey id must be an integer")
    if not 0 <= signed_prekey_id <= MAX_PREKEY_ID:
        raise PreKeyRequestError(f"signed prekey id out of range: {signed_prekey_id}")
    return signed_prekey_id.to_bytes(WIRE_PREKEY_ID_SIZE, "big")


def _wire_public(serialized: bytes, name: str) -> bytes:
    """Strip the internal ``0x05`` prefix for the wire."""
    try:
        raw = curve.parse_public(serialized)
    except Exception as exc:  # noqa: BLE001 - normalized to a protocol error
        raise PreKeyRequestError(f"{name} is not a valid public key") from exc
    if len(raw) != WIRE_PUBLIC_KEY_SIZE:
        raise PreKeyRequestError(f"{name} must serialize to 32 bytes")
    return raw


def _fixed(value: object, name: str, size: int) -> bytes:
    if not isinstance(value, (bytes, bytearray)) or len(value) != size:
        raise PreKeyRequestError(f"{name} must be exactly {size} bytes")
    return bytes(value)


def _registration_id(value: int) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
        raise PreKeyRequestError("registration id must fit uint32")
    return value.to_bytes(WIRE_REGISTRATION_ID_SIZE, "big")


# -- requests -------------------------------------------------------------------


def build_prekey_count_request(*, iq_id: str, to: JID = REFERENCE_SERVER_JID) -> Node:
    """``<iq type=get xmlns=encrypt to=…><count/></iq>``."""
    if not isinstance(iq_id, str) or not iq_id:
        raise PreKeyRequestError("iq_id must be non-empty text")
    if not isinstance(to, JID):
        raise PreKeyRequestError("to must be a JID")
    return Node(
        "iq",
        {"type": "get", "xmlns": PREKEY_NAMESPACE, "id": iq_id, "to": to},
        [Node("count")],
    )


def _signed_prekey_fields(signed_prekey: Any) -> tuple[int, bytes, bytes]:
    """Read (id, serialized public, signature) from either record shape.

    ``store.SignedPreKey`` names the public key ``public_key``;
    ``store.DeviceRecord`` names it ``signed_prekey_public_key``.  Both are
    accepted so callers need no adapter, but the *encoding* is identical.
    """
    prekey_id = getattr(signed_prekey, "signed_prekey_id", None)
    public = getattr(signed_prekey, "public_key", None)
    if public is None:
        public = getattr(signed_prekey, "signed_prekey_public_key", None)
    signature = getattr(signed_prekey, "signature", None)
    if signature is None:
        signature = getattr(signed_prekey, "signed_prekey_signature", None)
    return prekey_id, public, signature


def build_prekey_upload_request(
    *,
    iq_id: str,
    registration_id: int,
    identity_public_key: bytes,
    prekeys: Sequence[Any],
    signed_prekey: Any,
    to: JID = REFERENCE_SERVER_JID,
) -> Node:
    """``<iq type=set xmlns=encrypt>`` upload batch.

    ``prekeys`` are objects with ``prekey_id`` and ``public_key``;
    ``signed_prekey`` additionally carries ``signature``.  Child order follows
    the reference serializer: registration, type, identity, list, skey.
    """
    if not isinstance(iq_id, str) or not iq_id:
        raise PreKeyRequestError("iq_id must be non-empty text")
    if not isinstance(to, JID):
        raise PreKeyRequestError("to must be a JID")
    if not prekeys:
        raise PreKeyRequestError("an upload batch must contain at least one prekey")

    identity = _fixed(identity_public_key, "identity_public_key", curve.KEY_SIZE + 1)
    signed_id, signed_public_raw, signature_raw = _signed_prekey_fields(signed_prekey)
    signed_public = _fixed(
        signed_public_raw, "signed prekey public key", curve.KEY_SIZE + 1
    )
    signature = _fixed(signature_raw, "signed prekey signature", WIRE_SIGNATURE_SIZE)

    key_nodes = []
    seen_ids: set[int] = set()
    for record in prekeys:
        prekey_id = getattr(record, "prekey_id", None)
        encoded_id = _encode_prekey_id(prekey_id)
        # Reject duplicates instead of silently deduplicating: a repeated id
        # in one batch is a caller bug, not a batch to normalize.
        if prekey_id in seen_ids:
            raise PreKeyRequestError(f"duplicate prekey id in upload batch: {prekey_id}")
        seen_ids.add(prekey_id)
        key_nodes.append(
            Node("key", content=[
                Node("id", content=encoded_id),
                Node("value", content=_wire_public(
                    _fixed(getattr(record, "public_key", None), "prekey public key",
                           curve.KEY_SIZE + 1),
                    "prekey public key",
                )),
            ])
        )

    return Node(
        "iq",
        {"type": "set", "xmlns": PREKEY_NAMESPACE, "id": iq_id, "to": to},
        [
            Node("registration", content=_registration_id(registration_id)),
            Node("type", content=bytes([curve.DJB_TYPE])),
            Node("identity", content=_wire_public(identity, "identity_public_key")),
            Node("list", content=key_nodes),
            Node("skey", content=[
                Node("id", content=_encode_signed_prekey_id(signed_id)),
                Node("value", content=_wire_public(signed_public, "signed prekey public key")),
                Node("signature", content=signature),
            ]),
        ],
    )


def build_prekey_request(
    jids: Iterable[JID], *, iq_id: str, to: JID = REFERENCE_SERVER_JID
) -> Node:
    """``<iq type=get xmlns=encrypt><key><user jid=… reason=identity/></key></iq>``."""
    values = tuple(jids)
    if not values:
        raise PreKeyRequestError("at least one device JID is required")
    if not isinstance(iq_id, str) or not iq_id:
        raise PreKeyRequestError("iq_id must be non-empty text")
    if not isinstance(to, JID):
        raise PreKeyRequestError("to must be a JID")
    if any(not isinstance(jid, JID) or not jid.user or jid.server != MESSENGER_SERVER for jid in values):
        raise PreKeyRequestError("prekey JIDs must be non-empty Messenger JIDs")
    return Node("iq", {"type": "get", "xmlns": PREKEY_NAMESPACE, "id": iq_id, "to": to}, [
        Node("key", content=[Node("user", {"jid": jid, "reason": "identity"}) for jid in values])
    ])


# -- responses ------------------------------------------------------------------


def _root(response: Node) -> Node:
    if not isinstance(response, Node):
        raise PreKeyResponseError("response must be a Node")
    if response.tag == "list":
        return response
    if response.tag != "iq":
        raise PreKeyResponseError("response must be list or iq", node=response)
    if response.attributes.get("type") == "error":
        raise PreKeyResponseError("prekey IQ returned an error", node=response)
    lists = [x for x in _children(response) if x.tag == "list"]
    if len(lists) != 1:
        raise PreKeyResponseError("IQ must contain exactly one list node", node=response)
    return lists[0]


def parse_prekey_count(response: Node) -> int:
    """Parse ``<iq><count value="N"/></iq>``."""
    if not isinstance(response, Node):
        raise PreKeyResponseError("response must be a Node")
    if response.tag == "iq" and response.attributes.get("type") == "error":
        raise PreKeyResponseError("prekey count IQ returned an error", node=response)
    holder = response
    if response.tag == "iq":
        counts = [child for child in _children(response) if child.tag == "count"]
        if len(counts) != 1:
            raise PreKeyResponseError("count IQ must contain exactly one count node", node=response)
        holder = counts[0]
    elif response.tag != "count":
        raise PreKeyResponseError("response must be count or iq", node=response)

    raw = holder.attributes.get("value")
    if isinstance(raw, bool):
        raise PreKeyResponseError("count value must be an integer", node=holder)
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and raw.isdecimal():
        value = int(raw)
    else:
        raise PreKeyResponseError("count value must be a non-negative integer", node=holder)
    if value < 0:
        raise PreKeyResponseError("count value must be non-negative", node=holder)
    return value


def validate_prekey_upload_response(response: Node) -> None:
    """Accept only a successful ``iq``/``ack`` for an upload batch.

    The reference treats any ``sendIQ`` error as failure and mutates no local
    state; this validator expresses the same boundary.
    """
    if not isinstance(response, Node):
        raise PreKeyResponseError("upload response must be a Node")
    if response.tag not in {"iq", "ack"}:
        raise PreKeyResponseError("unexpected upload response tag", node=response)
    if response.tag == "iq":
        response_type = response.attributes.get("type")
        if response_type == "error":
            raise PreKeyResponseError("prekey upload IQ returned an error", node=response)
        if response_type != "result":
            raise PreKeyResponseError("prekey upload IQ must return type=result", node=response)


def _parse_bundle(jid: JID, user: Node) -> PreKeySuccess:
    # Registration always belongs to <user>; only identity/key/skey move into
    # <keys> when that wrapper is present (the bundle parser reads registration
    # from the user node, then swaps only the *key material* lookup to the
    # <keys> child).
    registration = _bytes(user, "registration", WIRE_REGISTRATION_ID_SIZE)
    keys_node = _one(user, "keys") or user
    identity = _bytes(keys_node, "identity", WIRE_PUBLIC_KEY_SIZE)
    skey = _one(keys_node, "skey")
    if skey is None:
        raise PreKeyResponseError("missing signed prekey", node=user)
    signed_id, signed_value, signature = (
        _key_id(skey), _key_value(skey), _bytes(skey, "signature", WIRE_SIGNATURE_SIZE)
    )
    one = _one(keys_node, "key")
    pre_id = _key_id(one) if one is not None else None
    pre_value = _key_value(one) if one is not None else None
    bundle = keys.PreKeyBundle(
        int.from_bytes(registration, "big"), jid.device, pre_id, signed_id,
        pre_value, signed_value, signature, curve.serialize_public(identity),
    )
    return PreKeySuccess(jid, SignalAddress(jid.user, jid.device), bundle)


def parse_prekey_response(response: Node, requested: Iterable[JID] | None = None) -> PreKeyResult:
    root = _root(response)
    successes: list[PreKeySuccess] = []
    failures: list[PreKeyFailure] = []
    for user in _children(root):
        if user.tag != "user":
            continue
        raw_jid = user.attributes.get("jid")
        if not isinstance(raw_jid, JID):
            raise PreKeyResponseError("prekey user has invalid jid", node=user)
        error = _one(user, "error")
        if error is not None:
            failures.append(PreKeyFailure(
                raw_jid, error.content if error.content is not None else "prekey request failed"
            ))
            continue
        try:
            successes.append(_parse_bundle(raw_jid, user))
        except PreKeyResponseError as exc:
            failures.append(PreKeyFailure(raw_jid, exc))
    if not successes and not failures:
        raise PreKeyResponseError("prekey response list is empty", node=root)
    if requested is not None:
        order = {jid: i for i, jid in enumerate(requested)}
        successes.sort(key=lambda x: order.get(x.jid, len(order)))
        failures.sort(key=lambda x: order.get(x.jid, len(order)))
    return PreKeyResult(tuple(successes), tuple(failures))


Fetch = Callable[[Node], Awaitable[Node] | Node]


async def retrieve_prekeys(
    jids: Iterable[JID], *, iq_id: str, fetch: Fetch, to: JID = REFERENCE_SERVER_JID
) -> PreKeyResult:
    request = build_prekey_request(jids, iq_id=iq_id, to=to)
    response = fetch(request)
    if inspect.isawaitable(response):
        response = await response
    return parse_prekey_response(response, jids)


# Descriptive aliases for callers.
build_encrypt_prekey_request = build_prekey_request
parse_prekey_result = parse_prekey_response


__all__ = [
    "MESSENGER_SERVER",
    "MAX_PREKEY_ID",
    "PREKEY_NAMESPACE",
    "REFERENCE_SERVER_JID",
    "WIRE_PREKEY_ID_SIZE",
    "WIRE_PUBLIC_KEY_SIZE",
    "WIRE_REGISTRATION_ID_SIZE",
    "WIRE_SIGNATURE_SIZE",
    "build_encrypt_prekey_request",
    "build_prekey_count_request",
    "build_prekey_request",
    "build_prekey_upload_request",
    "parse_prekey_count",
    "parse_prekey_response",
    "parse_prekey_result",
    "retrieve_prekeys",
    "validate_prekey_upload_response",
]
