"""Prekey digest: request, comparison and repair decision.

Traced from ``fbfiles_latest/0JY.js``; the prekey count/upload IQs do **not**
cover this path, so the client is the sole reference here.

Lifecycle
---------
1. An ``encrypt`` notification with a ``<digest/>`` child arrives
   (``WAHandleEncryptNotification`` case ``"digest"``, ``16736-16751``).
2. The client snapshots the keys it would upload and sends
   ``<iq type="get" xmlns="encrypt"><digest/></iq>``
   (``WASmaxOutPreKeysFetchDigestRequest``, ``148668-148682``).
3. The server answers ``<iq type="result"><digest>…</digest></iq>`` with
   registration id, signed-prekey id, a one-time-prekey id list and a keys hash
   (``WASmaxInPreKeysIdentityDigestBundleMixin``, ``148563``).
4. ``compareData`` (``148836-148901``) returns one of ``RegIdMismatch``,
   ``SignedPreKeyIdMismatch``, ``UnknownPreKey``, ``HashMismatch`` or ``ok``.
5. **Only a comparison error triggers repair** — ``generateAndUploadPreKeys``
   with reason ``"prekey digest comparison failed"``
   (``WARequestPreKeyDigest``, ``148971-148992``).  A request or server error
   does not repair; it is surfaced as a failure.

The legacy hash is SHA-1 over: identity public key ‖ signed-prekey public key ‖
signed-prekey signature ‖ each **server-listed** one-time prekey public key, in
the server's order (``_`` at ``148903-148921``).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ..store.keystore import KeyStore
from ..transport.node import JID, Node
from .protocol import PREKEY_NAMESPACE, REFERENCE_SERVER_JID

#: Comparison outcomes, matching the client's strings exactly.
OK = "ok"
REG_ID_MISMATCH = "RegIdMismatch"
SIGNED_PREKEY_ID_MISMATCH = "SignedPreKeyIdMismatch"
UNKNOWN_PREKEY = "UnknownPreKey"
HASH_MISMATCH = "HashMismatch"

_MISMATCHES = frozenset({
    REG_ID_MISMATCH, SIGNED_PREKEY_ID_MISMATCH, UNKNOWN_PREKEY, HASH_MISMATCH,
})


class PreKeyDigestError(ValueError):
    """The digest response is malformed."""


@dataclass(frozen=True, slots=True)
class PreKeyDigest:
    """The server's view of this device's published key material."""

    registration_id: int
    signed_prekey_id: int
    prekey_ids: tuple[int, ...]
    hash: bytes
    is_pq_hash: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.hash, (bytes, bytearray)) or not self.hash:
            raise PreKeyDigestError("digest hash must be non-empty bytes")


def build_digest_request(*, iq_id: str, to: JID = REFERENCE_SERVER_JID) -> Node:
    """``<iq type="get" xmlns="encrypt"><digest/></iq>``."""
    if not isinstance(iq_id, str) or not iq_id:
        raise ValueError("iq_id must be a non-empty string")
    return Node(
        "iq",
        {"type": "get", "xmlns": PREKEY_NAMESPACE, "id": iq_id, "to": to},
        [Node("digest")],
    )


def _children(node: Node) -> list[Node]:
    return [c for c in (node.content or []) if isinstance(c, Node)] if isinstance(node.content, list) else []


def _int_content(node: Node | None, *, size: int | None = None) -> int | None:
    if node is None or not isinstance(node.content, (bytes, bytearray)):
        return None
    raw = bytes(node.content)
    if size is not None and len(raw) != size:
        return None
    return int.from_bytes(raw, "big")


def parse_digest_response(response: Node) -> PreKeyDigest:
    """Parse ``<iq type="result"><digest>…</digest></iq>``.

    Raises :class:`PreKeyDigestError` on an error IQ or a missing required field.
    """
    if not isinstance(response, Node):
        raise PreKeyDigestError("digest response must be a Node")
    if response.tag == "iq" and response.attributes.get("type") == "error":
        raise PreKeyDigestError("digest IQ returned an error")
    holder = response
    if response.tag == "iq":
        digests = [c for c in _children(response) if c.tag == "digest"]
        if len(digests) != 1:
            raise PreKeyDigestError("digest IQ must contain exactly one digest node")
        holder = digests[0]
    elif response.tag != "digest":
        raise PreKeyDigestError("response must be an iq or digest node")

    registration_id = _int_content(next((c for c in _children(holder) if c.tag == "registration"), None), size=4)
    if registration_id is None:
        raise PreKeyDigestError("digest is missing a 4-byte registration id")
    skey = next((c for c in _children(holder) if c.tag == "skey"), None)
    signed_prekey_id = _int_content(
        next((c for c in _children(skey) if c.tag == "id"), None) if skey is not None else None,
        size=3,
    )
    if signed_prekey_id is None:
        raise PreKeyDigestError("digest is missing a 3-byte signed-prekey id")

    prekey_ids: list[int] = []
    list_node = next((c for c in _children(holder) if c.tag == "list"), None)
    if list_node is not None:
        for child in _children(list_node):
            if child.tag != "id":
                continue
            value = _int_content(child, size=3)
            if value is None:
                raise PreKeyDigestError("digest list id must be 3 bytes")
            prekey_ids.append(value)

    hash_node = next((c for c in _children(holder) if c.tag == "hash"), None)
    if hash_node is None or not isinstance(hash_node.content, (bytes, bytearray)):
        raise PreKeyDigestError("digest is missing a keys hash")

    return PreKeyDigest(
        registration_id=registration_id,
        signed_prekey_id=signed_prekey_id,
        prekey_ids=tuple(prekey_ids),
        hash=bytes(hash_node.content),
    )


def _raw32(key: bytes, field: str) -> bytes:
    """Strip the ``0x05`` type prefix: the digest hashes **raw 32-byte** keys.

    Confirmed against a live server digest (2026-11-27): hashing the 33-byte
    serialized forms never matches; hashing the raw 32-byte forms does.  The
    client's ``keyPair.publicKey`` is 32 bytes and ``serializePubKey`` is only
    applied when a key goes on the wire, not when it is hashed.
    """
    value = bytes(key)
    if len(value) == 33:
        if value[0] != 0x05:
            raise PreKeyDigestError(f"{field} has an unexpected type byte")
        return value[1:]
    if len(value) != 32:
        raise PreKeyDigestError(f"{field} must be 32 or 33 bytes")
    return value


def legacy_keys_hash(
    identity_public: bytes,
    signed_prekey_public: bytes,
    signed_prekey_signature: bytes,
    prekey_publics,
) -> bytes:
    """SHA-1 over the legacy digest input, in the client's exact order.

    Inputs are the **raw 32-byte** public keys (see :func:`_raw32`); a 33-byte
    ``0x05``-prefixed value is accepted and stripped.  ``prekey_publics`` must
    already be in the **server's** order — the client hashes them in the order
    the digest listed them, not sorted.
    """
    digest = hashlib.sha1()
    digest.update(_raw32(identity_public, "identity_public"))
    digest.update(_raw32(signed_prekey_public, "signed_prekey_public"))
    digest.update(bytes(signed_prekey_signature))
    for public in prekey_publics:
        digest.update(_raw32(public, "prekey_public"))
    return digest.digest()


async def compare_digest(store: KeyStore, server: PreKeyDigest) -> str:
    """Compare a server digest against local state; returns an outcome string.

    Order matches the client: registration, signed-prekey id, unknown prekey,
    then the hash.
    """
    device = await store.load_device()
    if device is None:
        raise PreKeyDigestError("no local device to compare against")
    if server.registration_id != device.registration_id:
        return REG_ID_MISMATCH
    if server.signed_prekey_id != device.signed_prekey_id:
        return SIGNED_PREKEY_ID_MISMATCH

    # Every id the server lists must exist locally, or the hash cannot be built.
    publics: list[bytes] = []
    for prekey_id in server.prekey_ids:
        record = await store.get_prekey(prekey_id)
        if record is None:
            return UNKNOWN_PREKEY
        publics.append(record.public_key)

    expected = legacy_keys_hash(
        device.identity_public_key,
        device.signed_prekey_public_key,
        device.signed_prekey_signature,
        publics,
    )
    return OK if expected == server.hash else HASH_MISMATCH


async def request_digest(request) -> PreKeyDigest:
    """Send the digest IQ and parse the response."""
    response = await request(build_digest_request(iq_id="prekey-digest"))
    return parse_digest_response(response)


async def request_and_compare(request, store: KeyStore) -> str:
    """Full round trip: request, parse, compare.  Returns an outcome string."""
    return await compare_digest(store, await request_digest(request))


def needs_repair(outcome: str) -> bool:
    """True only for a comparison mismatch — never for a transport failure."""
    return outcome in _MISMATCHES


__all__ = [
    "HASH_MISMATCH",
    "OK",
    "PreKeyDigest",
    "PreKeyDigestError",
    "REG_ID_MISMATCH",
    "SIGNED_PREKEY_ID_MISMATCH",
    "UNKNOWN_PREKEY",
    "build_digest_request",
    "compare_digest",
    "legacy_keys_hash",
    "needs_repair",
    "parse_digest_response",
    "request_and_compare",
    "request_digest",
]
