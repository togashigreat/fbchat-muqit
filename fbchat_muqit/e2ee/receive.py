"""Python-native E2EE receive coordinator.

The receiver never touches a socket.  It consumes already-demultiplexed nodes
from an :class:`E2EEConnection`-shaped event source, so
:class:`~fbchat_muqit.e2ee.coordinator.AsyncRequestCoordinator` remains the sole
reader of the WebSocket and the sole owner of request correlation.
"""
from __future__ import annotations

import asyncio
import inspect
from collections import deque
from dataclasses import dataclass
from typing import Literal, Protocol

from google.protobuf.message import DecodeError

from ..models.enums import E2EESignalType, UndecryptableReason
from ..models.events import EditEvent, MessageReaction, MessageUnsend, UndecryptableEvent
from ..models.message import Message
from ..models.timestamps import DeliveryReceipt, ReadReceipt
from .application.armadillo_messages import decode_armadillo_message
from .application.envelope import (
    ConsumerEnvelope,
    MessageContext,
    ReceiveApplicationError,
    RECOGNIZED_SUB_PROTOCOLS,
    UnsupportedApplicationEnvelope,
    decode_application,
    decode_consumer_application,
    utc_from_unix,
)
from .armadillo.proto.waConsumerApplication import WAConsumerApplication_pb2 as consumer_pb
from .coordinator import LifecycleEvent
from ..models.enums import ChatState
from .chatstate import parse_chatstate
from .retry import RetryReceipt, parse_retry_receipt
from .directory.model import ObservedDeviceList
from .directory.parser import parse_device_notification
from .signal import curve, keys
from .signal.errors import (
    NoSessionError,
    NoOneTimeKeyError,
    NoSignedPreKeyError,
    OldCounterError,
    SignalError,
    UntrustedIdentityError,
)
from .signal.record import SessionRecord
from .signal.protocol import PreKeySignalMessage, SignalAddress, SignalMessage
from .signal.session import (
    InMemoryIdentityKeyStore,
    InMemoryPreKeyStore,
    InMemorySessionStore,
    InMemorySignedPreKeyStore,
    SessionBuilder,
    SessionCipher,
)
from .store.keystore import KeyStore
from .store.records import DeviceRecord, IdentitySaveStatus, OneTimePreKey
from .transport.node import JID, Node
from .transport.unpack import E2EEReceiveError, ReceiveUnpackError


class ReceiveNodeError(E2EEReceiveError):
    """The binary node is malformed or unsupported.

    Deterministic for the same bytes: the stanza is consumed after the reference
    nack and the failure is surfaced to the caller.
    """

    retryable = False


class ReceiveStanzaError(E2EEReceiveError):
    """An encrypted message stanza is malformed.

    Deterministic for the same bytes; the reference replies 488 and moves on.
    """

    retryable = False


class ReceiveUnsupportedError(E2EEReceiveError):
    """A known but unsupported *envelope* variant was encountered.

    Deterministic for the same bytes.  This is deliberately **not** used for a
    recognised-but-uninterpreted ``MessageApplication`` subprotocol: those are
    valid wire content, and are surfaced as :class:`UnsupportedApplicationMessage`
    instead.
    """

    retryable = False


class ReceiveSignalError(E2EEReceiveError):
    """Signal decryption failed for this ciphertext.

    Deterministic for the same bytes: the session state is only advanced by this
    receiver, and the queue is single-consumer and head-of-line, so no later
    stanza can repair the state while this one is still at the head.

    Since R3 this failure is **not raised** from :meth:`E2EEReceiver.receive`.
    The reference answers a decrypt failure with a retry receipt + ``ack 0``
    and surfaces ``UndecryptableMessage``; the receiver
    does the same and returns that event, carrying this exception in its
    ``error`` field.  The class remains the classification of the failure.
    """

    retryable = False


class ReceiveUnknownSessionError(ReceiveSignalError):
    """An established-session message has no durable session.

    Reported through :class:`UndecryptableMessage` like any other decrypt
    failure: the reference sends a retry receipt and ``ack 0`` so the sender
    re-encrypts, which is how the missing ``pkmsg``
    session gets a chance to be established.
    """

    retryable = False


class ReceiveMalformedSignalError(ReceiveSignalError):
    """The ``<enc>`` ciphertext could not be parsed as a Signal message.

    The reference reaches this case inside its DM decrypt when it parses a
    ``pkmsg`` or ``msg`` body, which returns an error that flows into the same
    decrypt-failure branch as a MAC or session failure: retry receipt +
    ``ack 0`` + ``UndecryptableMessage``.  It is **not** a protobuf failure —
    491 is reserved for the decrypted application payload.
    """

    retryable = False


class ReceiveIdentityError(E2EEReceiveError):
    """The sender identity is not accepted by the durable trust policy.

    Both origins are trust-policy decisions, not transient conditions: an
    ``UntrustedIdentityError`` from the Signal layer, and ``save_identity()``
    returning ``REJECTED``/``CHANGED``.  The stores never escalate a rejection
    into an acceptance on a later attempt, so retrying the same bytes always
    produces the same result.  Terminal.

    Deliberate deviation from the reference, which sends a retry receipt for any
    DM decrypt error including an untrusted identity: that retry is coupled to
    its clear-and-retry policy, which this client does not implement (identities
    are pinned), so a retry could not change the outcome.
    """

    retryable = False


class ReceivePersistenceError(E2EEReceiveError):
    """Durable receive state could not be committed.

    Transient by definition: storage can recover.  Retained for bounded retries,
    which is what the phase-based resume in :meth:`E2EEReceiver._process` exists
    for.
    """

    retryable = True


class ReceiveClosedError(E2EEReceiveError):
    """The receiver was closed by its owner."""

    retryable = False


class ReceiveStanzaAbandonedError(E2EEReceiveError):
    """A retryable failure exhausted its automatic attempt budget.

    Raised **instead of** the original exception, so a caller can tell
    "retried, and the stanza was then dropped" apart from "retryable failure,
    stanza still pending".

    This is an explicit loss, not a success: for a persistent local storage
    failure the stanza is removed from the pending queue without being persisted
    and **without a delivery receipt**.  The message is only recovered if the
    server redelivers it, which it may do because no receipt was sent.
    """

    retryable = False

    def __init__(
        self,
        original: BaseException,
        *,
        message_id: str | None,
        sender: JID | None,
        attempts: int,
    ) -> None:
        super().__init__(
            f"stanza {message_id or '<unknown>'} abandoned after {attempts} "
            f"attempts: {type(original).__name__}"
        )
        self.original = original
        self.message_id = message_id
        self.sender = sender
        self.attempts = attempts


class ReceiveEventSource(Protocol):
    """An already-demultiplexed node stream (``E2EEConnection`` satisfies this)."""

    async def next_event(self, *, timeout: float | None = None) -> LifecycleEvent: ...


@dataclass(frozen=True, slots=True)
class ReceivedMessage:
    """One decrypted inbound E2EE message.

    Only what R1 can honestly support is exposed: identity, timing, the
    decrypted text, and the content branch it came from.  The opaque
    ``consumer_application`` bytes are retained so later phases can extend the
    model without re-parsing or redesigning the wire layer.
    """

    message_id: str
    sender: JID
    sender_address: SignalAddress
    timestamp: int | None
    text: str | None
    content_type: str | None
    signal_type: Literal["msg", "pkmsg"]
    consumer_application: bytes
    model: Message | None = None
    """The public model for this message (M0.5), or ``None`` when the branch is
    not interpreted.  Kept alongside the internal fields so existing callers and
    the observation harnesses keep working while the public layer beds in."""

    action: MessageReaction | EditEvent | MessageUnsend | None = None
    """The public action event carried by this stanza (currently a revoke).

    A revoke is not a content branch, so it produces no model; attaching it here
    is what stops it being silently dropped.  When both ``model`` and ``action``
    are ``None`` the payload carried no branch this client recognises.
    """


@dataclass(frozen=True, slots=True)
class UndecryptableMessage:
    """An inbound ``<message>`` this receiver could not decrypt or interpret.

    ``reason`` distinguishes the cases the reference treats separately:

    * ``"unavailable"`` — an ``<unavailable/>`` child, acked with error 0 and
      never decrypted.
    * ``"unsupported_stanza"`` — no recognised ``<enc>`` child, nacked 488.
    * ``"decrypt_failed"`` — Signal decryption failed; the reference sends a
      retry receipt + ``ack 0`` and dispatches this event.
    * ``"replay"`` — the message is older than the receiver chain, so it was
      already processed.  The reference ignores it and still receipts the node,
      which this receiver mirrors: no retry receipt and no ``ack 0``.

    In every case the stanza is consumed, so the queue continues.  ``error``
    carries the classifying Signal failure for the decrypt reasons (``None``
    otherwise), and ``retry_count`` is the count carried by the retry receipt
    this event sent, or ``None`` when no receipt was sent (cap reached, or a
    replay).
    """

    message_id: str | None
    sender: JID | None
    timestamp: int | None
    reason: Literal["unavailable", "unsupported_stanza", "decrypt_failed", "replay"]
    unavailable_type: str | None
    raw_node: Node
    signal_type: Literal["msg", "pkmsg"] | None = None
    error: BaseException | None = None
    retry_count: int | None = None
    event: UndecryptableEvent | None = None
    """The public event mirror of this outcome, delivered on
    ``EventType.E2EE_EVENT``.  Never carries key material or a traceback."""


@dataclass(frozen=True, slots=True)
class InboundNotification:
    """An inbound ``<notification>`` node, acknowledged but not interpreted.

    ``encrypt_type`` carries the subtype of a ``type="encrypt"`` notification:
    ``"count"`` (the server wants more one-time prekeys), ``"digest"`` (prekey
    digest mismatch) or ``"identity"`` (a peer's keys changed).  The client
    bundle dispatches on exactly this child tag
    (``WAHandleEncryptNotification``).  Callers act on it; the receiver itself
    only classifies and acknowledges, because acting requires the
    request/response coordinator.
    """

    notification_id: str | None
    sender: JID | None
    notification_type: str | None
    raw_node: Node
    encrypt_type: str | None = None
    device_list: "ObservedDeviceList | None" = None
    #: True when the notification describes *our own* device list.
    own_account_change: bool = False

    @property
    def needs_prekey_replenishment(self) -> bool:
        """True when the server asked for more one-time prekeys."""
        return self.notification_type == "encrypt" and self.encrypt_type == "count"

    @property
    def is_own_account_change(self) -> bool:
        """True when this notification describes our own device list.

        The client responds to its own device change by notifying recent
        participants so they drop cached lists and stale sessions
        (``MAWTaskDefinitions`` ``notifyDeviceRegistration``).  Callers need
        this flag to do the same; the receiver itself never sends.
        """
        return self.own_account_change


@dataclass(frozen=True, slots=True)
class InboundChatState:
    """An inbound ``<chatstate>``: a peer's typing/idle/recording signal.

    Never acknowledged — the client's handler resolves ``NO_ACK``.  ``state``
    is a :class:`~fbchat_muqit.models.enums.ChatState`.
    """

    sender: JID
    participant: JID | None
    state: ChatState
    raw_node: Node


@dataclass(frozen=True, slots=True)
class InboundReceipt:
    """An inbound ``<receipt>`` node, acknowledged but not interpreted.

    Receipts are never answered with another receipt, so this cannot loop.
    """

    receipt_id: str | None
    sender: JID | None
    receipt_type: str | None
    raw_node: Node
    retry: RetryReceipt | None = None
    """The parsed retry request, when ``receipt_type == "retry"``.

    A retry receipt names one of *our* messages the peer could not decrypt and
    carries the peer's keys so the sender can rebuild a session and resend.
    ``None`` for every other receipt type, and for a retry receipt too damaged
    to be actionable.
    """
    event: ReadReceipt | DeliveryReceipt | None = None
    """The public read/delivery event, when this receipt carries one.

    ``type="retry"`` and ``type="server-error"`` produce no event: they are not
    a statement about delivery or reading.
    """


@dataclass(frozen=True, slots=True)
class OfflineSyncPreview:
    """``<ib><offline_preview .../></ib>`` — queue depth before replay."""

    total: int
    messages: int
    receipts: int
    notifications: int
    raw_node: Node


@dataclass(frozen=True, slots=True)
class OfflineSyncCompleted:
    """``<ib><offline count=.../></ib>`` — offline replay finished."""

    count: int
    raw_node: Node


@dataclass(frozen=True, slots=True)
class InboundIB:
    """An ``<ib>`` node with no recognised offline telemetry."""

    child_tags: tuple[str, ...]
    raw_node: Node


@dataclass(frozen=True, slots=True)
class UnsupportedInboundNode:
    """A node class this receiver recognises but does not act on.

    Returned rather than discarded so callers can see it; no protocol reply is
    generated for it.
    """

    tag: str
    node_id: str | None
    raw_node: Node


@dataclass(frozen=True, slots=True)
class UnsupportedApplicationMessage:
    """A decrypted message whose application subprotocol we recognise but do not interpret.

    The reference decodes every ``MessageApplication`` subprotocol it knows:
    ``consumerMessage`` and ``multiDevice`` and
    ``armadillo`` are unmarshalled, ``businessMessage``/``paymentMessage``/``voip``
    are surfaced as opaque wrappers.  All of them are dispatched and answered with
    a normal delivery receipt — none is a protocol error.  Until this client
    interprets them, they are surfaced here so the queue can continue and a later
    milestone can add semantics without redesigning the receive path.

    ``application_payload`` is the already-decrypted subprotocol payload (not
    ciphertext), retained for that future work.
    """

    message_id: str
    sender: JID
    sender_address: SignalAddress
    timestamp: int | None
    sub_protocol: str
    sub_protocol_version: int | None
    application_payload: bytes
    raw_node: Node


#: Everything :meth:`E2EEReceiver.receive` can return.
InboundEvent = (
    ReceivedMessage
    | UnsupportedApplicationMessage
    | UndecryptableMessage
    | InboundNotification
    | InboundReceipt
    | OfflineSyncPreview
    | OfflineSyncCompleted
    | InboundIB
    | UnsupportedInboundNode
)


class NodeSender(Protocol):
    """A fire-and-forget node write (``E2EEConnection.send`` satisfies this)."""

    async def __call__(self, node: Node) -> None: ...


#: Reference nack codes.  ``NackUnhandledError`` (500) is
#: defined there but never emitted, so this module does not emit it either.
NACK_PARSING_ERROR = 487
NACK_UNRECOGNIZED_STANZA = 488
NACK_INVALID_PROTOBUF = 491


def build_ack(node: Node, *, error: int | None = None) -> Node:
    """Build the reference acknowledgement for one inbound node.

    Mirrors the reference ack builder: ``class`` is the acknowledged node's
    tag, ``id`` its id, ``to`` its sender.  ``participant``/``recipient`` are copied when
    present.  ``type`` is copied **only for non-message tags**, and ``error`` is
    omitted when zero.  Attributes whose value is absent are dropped, which is
    what the reference encoder does.
    """
    attributes: dict[str, object] = {"class": node.tag}
    node_id = node.attributes.get("id")
    if isinstance(node_id, str) and node_id:
        attributes["id"] = node_id
    sender = node.attributes.get("from")
    if isinstance(sender, JID):
        attributes["to"] = sender
    for name in ("participant", "recipient"):
        value = node.attributes.get(name)
        if isinstance(value, JID):
            attributes[name] = value
    if node.tag != "message":
        node_type = node.attributes.get("type")
        if isinstance(node_type, str) and node_type:
            attributes["type"] = node_type
    if error:
        attributes["error"] = error
    return Node("ack", attributes)


def build_message_receipt(node: Node) -> Node:
    """Build the delivery receipt for one successfully processed message.

    Mirrors the reference's delivery receipt.
    No ``type`` is emitted: the reference's delivered receipt type is the empty
    string, which its encoder drops, and we do not implement presence state.
    """
    attributes: dict[str, object] = {"id": node.attributes["id"]}
    sender = node.attributes.get("from")
    if isinstance(sender, JID):
        attributes["to"] = sender
    for name in ("recipient", "participant"):
        value = node.attributes.get(name)
        if isinstance(value, JID):
            attributes[name] = value
    return Node("receipt", attributes)


#: Serialized zero-valued ``waAdv.ADVSignedDeviceIdentity``, as a Messenger
#: client puts it on the wire.
#:
#: A client emits ``<device-identity>`` inside a retry receipt's ``<keys>``
#: whenever ``<keys>`` is present, carrying the serialized account identity.
#: That identity is only ever populated by WhatsApp device pairing; Messenger
#: registers through ICDC and never receives an ADV identity.  This client
#: therefore sets a zero-valued struct so the field is well-formed — the same
#: workaround other Messenger implementations use ("a hack", because the field
#: must be set even though there is no real identity to put in it).
#:
#: Wire layout (proto2, verified by marshalling the same struct with the pinned
#: proto at ``proto/waAdv/WAAdv.proto``): ``details`` present-but-empty
#: (``0a00``), then ``accountSignatureKey`` (32 zero bytes), ``accountSignature``
#: (64), ``deviceSignature`` (64) — 168 bytes total.  These are *not* secrets and
#: *not* a valid WhatsApp ADV identity: there is no server-issued ``details`` and
#: no account signature to carry.  No decoder in the pinned reference reads this
#: child on the retry path, so it is a format-completeness field only.
DEVICE_IDENTITY_PLACEHOLDER = (
    b"\x0a\x00"                        # details, present but empty
    + b"\x12\x20" + b"\x00" * 32       # accountSignatureKey
    + b"\x1a\x40" + b"\x00" * 64       # accountSignature
    + b"\x22\x40" + b"\x00" * 64       # deviceSignature
)


def _wire_public(serialized: bytes, name: str) -> bytes:
    """Strip the internal ``0x05`` prefix for the wire.

    Both prekey uploads and retry-receipt key bundles carry raw 32-byte
    values; the prefix only exists in
    the Signal object representation.
    """
    try:
        raw = curve.parse_public(serialized)
    except Exception as exc:  # noqa: BLE001 - normalized to a builder error
        raise ValueError(f"{name} is not a valid public key") from exc
    if len(raw) != curve.KEY_SIZE:
        raise ValueError(f"{name} must serialize to {curve.KEY_SIZE} bytes")
    return raw


def _key_id(value: object, name: str, *, minimum: int) -> bytes:
    """Encode a 24-bit prekey id the way the reference does.

    One-time ids start at 1 (0 is indistinguishable from "absent" in the
    Signal prekey message); signed ids may be 0 (last-resort key).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if not minimum <= value <= 0xFFFFFF:
        raise ValueError(f"{name} out of range: {value}")
    return value.to_bytes(3, "big")


def build_retry_keys(
    *,
    identity_public_key: bytes,
    prekey_id: int,
    prekey_public_key: bytes,
    signed_prekey_id: int,
    signed_prekey_public_key: bytes,
    signed_prekey_signature: bytes,
) -> Node:
    """Build the ``<keys>`` child of a retry receipt.

    The bundle lets the peer rebuild a session directly from the receipt instead
    of fetching one from the server.  Child order and encodings follow the
    reference: ``type``, ``identity``, one-time ``key``, signed ``skey``,
    ``device-identity``.

    ``<device-identity>`` carries :data:`DEVICE_IDENTITY_PLACEHOLDER`: the
    zero-valued ADV identity a Messenger client registers with.  A properly
    signed WhatsApp ADV identity needs server-issued pairing state this client
    never obtains, and no reference decoder reads this child on the retry path.
    """
    identity = _wire_public(identity_public_key, "identity public key")
    prekey_public = _wire_public(prekey_public_key, "prekey public key")
    signed_public = _wire_public(signed_prekey_public_key, "signed prekey public key")
    if not isinstance(signed_prekey_signature, (bytes, bytearray)) or (
        len(signed_prekey_signature) != curve.SIGNATURE_SIZE
    ):
        raise ValueError(
            f"signed prekey signature must be {curve.SIGNATURE_SIZE} bytes"
        )
    return Node("keys", content=[
        Node("type", content=bytes([curve.DJB_TYPE])),
        Node("identity", content=identity),
        Node("key", content=[
            Node("id", content=_key_id(prekey_id, "prekey id", minimum=1)),
            Node("value", content=prekey_public),
        ]),
        Node("skey", content=[
            Node("id", content=_key_id(
                signed_prekey_id, "signed prekey id", minimum=0)),
            Node("value", content=signed_public),
            Node("signature", content=bytes(signed_prekey_signature)),
        ]),
        Node("device-identity", content=DEVICE_IDENTITY_PLACEHOLDER),
    ])


def build_retry_receipt(
    node: Node,
    *,
    retry_count: int,
    registration_id: int,
    keys: Node | None = None,
) -> Node:
    """Build the retry receipt for one undecryptable ``<message>``.

    Mirrors the reference's retry receipt: a ``<receipt type="retry">``
    addressed like the delivery receipt, carrying ``<retry count id t v/>`` and
    the 4-byte big-endian ``<registration>``.  ``keys`` (see
    :func:`build_retry_keys`) is included from the second retry onward, which is
    the reference's rule.
    """
    if isinstance(retry_count, bool) or not isinstance(retry_count, int) or retry_count < 1:
        raise ValueError("retry count must be a positive integer")
    if isinstance(registration_id, bool) or not isinstance(registration_id, int) or (
        not 0 <= registration_id <= 0xFFFFFFFF
    ):
        raise ValueError("registration id must fit uint32")
    attributes: dict[str, object] = {"id": node.attributes["id"]}
    sender = node.attributes.get("from")
    if isinstance(sender, JID):
        attributes["to"] = sender
    for name in ("recipient", "participant"):
        value = node.attributes.get(name)
        if isinstance(value, JID):
            attributes[name] = value
    attributes["type"] = "retry"
    children = [
        Node("retry", {
            "count": retry_count,
            "id": node.attributes["id"],
            # The reference copies the message timestamp verbatim; a missing
            # value is dropped by the encoder, like every other absent attribute.
            "t": node.attributes.get("t"),
            "v": 1,
        }),
        Node("registration", content=registration_id.to_bytes(4, "big")),
    ]
    if keys is not None:
        children.append(keys)
    return Node("receipt", attributes, children)


#: How many times one retained stanza may be re-attempted after a *transient*
#: failure before it is consumed and the failure surfaced to the caller.  This
#: bounds the retry contract: a caller loop that simply calls ``receive()`` again
#: cannot spin forever on a failure that never clears.
MAX_STANZA_ATTEMPTS = 3

#: Reference cap on retry receipts for one message id: the
#: count is incremented per decrypt failure and no receipt is sent once it
#: reaches this value.  Retry receipts 1..4 are therefore sent at most.
MAX_RETRY_RECEIPTS = 5

#: Bound on the in-memory per-message retry counter.  The reference keeps an
#: unbounded map; a bounded FIFO is safe here because the count is recoverable
#: from the ``count`` attribute on a re-sent ``<enc>`` child, so evicting an id
#: can only lose history, not the cap.
RETRY_TRACKING_LIMIT = 256


@dataclass(slots=True)
class _PendingStanza:
    message_id: str
    timestamp: int | None
    sender: JID
    signal_address: SignalAddress
    child: Node
    #: The enclosing ``<message>`` node, needed to build its receipt.
    node: Node | None = None
    result: ReceivedMessage | UnsupportedApplicationMessage | None = None
    record: SessionRecord | None = None
    identity: bytes | None = None
    consumed_prekey: int | None = None
    phase: int = 0
    receipt_sent: bool = False
    #: Automatic attempts already spent on this stanza (see MAX_STANZA_ATTEMPTS).
    attempts: int = 0
    #: True once this stanza's retry attempt has been decided.  Set *before* the
    #: count is taken and the receipt built, so a transport-write retry of the
    #: same stanza can never advance the counter or mint a second key bundle.
    retry_decided: bool = False
    #: The retry count for the decided attempt, or None when no receipt is due.
    retry_count: int | None = None
    #: The receipt built for the decided attempt, reused verbatim on write retry.
    retry_receipt: Node | None = None
    retry_sent: bool = False
    ack_sent: bool = False


def build_read_receipt(
    to: JID,
    message_ids: tuple[str, ...],
    *,
    timestamp: int | None = None,
    read_self: bool = False,
) -> Node:
    """Build a ``<receipt type="read">`` for one or more messages.

    Shape: the first id is the ``id`` attribute, the rest
    travel as ``<list><item id=…/></list>``.  ``read_self`` sends
    ``type="read-self"``, which is what a client with read receipts disabled
    sends.  No ``participant`` is set: the reference only adds it for group
    servers, and Messenger threads are not one.
    """
    if not isinstance(to, JID):
        raise TypeError("to must be a JID")
    if not message_ids:
        raise ValueError("at least one message id is required")
    for value in message_ids:
        if not isinstance(value, str) or not value:
            raise ValueError("message ids must be non-empty strings")
    attributes: dict[str, object] = {
        "id": message_ids[0],
        "type": "read-self" if read_self else "read",
        "to": to,
    }
    if timestamp is not None:
        attributes["t"] = timestamp
    children = []
    if len(message_ids) > 1:
        children.append(Node("list", content=[
            Node("item", {"id": value}) for value in message_ids[1:]
        ]))
    return Node("receipt", attributes, children)


def signal_address_for_jid(jid: JID) -> SignalAddress:
    if not isinstance(jid, JID) or jid.server != "msgr" or not jid.user:
        raise ReceiveStanzaError("sender must be a Messenger JID")
    for name, maximum in (("device", 65535), ("agent", 255)):
        value = getattr(jid, name)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
            raise ReceiveStanzaError(f"invalid sender {name}")
    if jid.integrator:
        raise ReceiveUnsupportedError("Messenger integrator mapping is unsupported")
    name = f"{jid.user}_{jid.agent}" if jid.agent else jid.user
    return SignalAddress(name, jid.device)


def _timestamp(value: object) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ReceiveNodeError("message timestamp must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ReceiveNodeError("message timestamp must be an integer") from exc


def extract_message_stanzas(node: Node) -> tuple[_PendingStanza, ...]:
    """Return one pending stanza per supported ``<enc>`` child.

    Inbound ``<message>`` nodes carry unrelated children (``participants``,
    ``franking``, ``trace``, ``meta``, …); the reference skips those rather than
    rejecting the message, so only ``enc`` children are extracted.  Every
    ``enc`` child is still validated strictly when it is processed.
    """
    if not isinstance(node, Node):
        raise ReceiveNodeError("decoded value is not a binary node")
    if node.tag != "message":
        raise ReceiveUnsupportedError(f"unsupported binary node: {node.tag}")
    attrs = node.attributes
    sender = attrs.get("from")
    if not isinstance(sender, JID):
        raise ReceiveNodeError("message is missing a supported sender JID")
    message_id = attrs.get("id")
    if not isinstance(message_id, str) or not message_id:
        raise ReceiveNodeError("message is missing a textual id")
    timestamp = _timestamp(attrs.get("t"))
    if not isinstance(node.content, list) or not node.content:
        raise ReceiveStanzaError("message has no children")
    encrypted = [
        child for child in node.content
        if isinstance(child, Node) and child.tag == "enc"
    ]
    if not encrypted:
        raise ReceiveStanzaError("message has no encrypted stanza")
    # Stanza validation is lazy: a bad later child must not discard earlier ones.
    address = signal_address_for_jid(sender)
    return tuple(
        _PendingStanza(message_id, timestamp, sender, address, child, node=node)
        for child in encrypted
    )


def _validate_stanza(child: Node) -> tuple[str, int, bytes]:
    if not isinstance(child, Node) or child.tag != "enc":
        raise ReceiveStanzaError("message contains a non-enc child")
    attrs = child.attributes
    kind = attrs.get("type")
    if kind not in ("msg", "pkmsg"):
        raise ReceiveUnsupportedError("unsupported encrypted stanza type")
    version = attrs.get("v")
    if version not in (3, "3") or isinstance(version, bool):
        raise ReceiveUnsupportedError("unsupported encrypted stanza version")
    if not isinstance(child.content, bytes) or not child.content:
        raise ReceiveStanzaError("encrypted stanza content must be non-empty bytes")
    return kind, 3, child.content


#: Notification ``type`` values whose payload is a server statement about a
#: peer's encryption state rather than a normal notification.
ENCRYPT_NOTIFICATION = "encrypt"

#: Child tags that identify an ``encrypt`` notification's subtype.  The client
#: bundle dispatches on the child tag, not on an attribute
#: (``WAHandleEncryptNotification``).
_ENCRYPT_SUBTYPES = ("count", "digest", "identity")


def _encrypt_notification_type(node: Node) -> str | None:
    """The subtype of a ``type="encrypt"`` notification, or ``None``."""
    if not isinstance(node, Node) or node.tag != "notification":
        return None
    if node.attributes.get("type") != ENCRYPT_NOTIFICATION:
        return None
    children = node.content if isinstance(node.content, list) else []
    for child in children:
        if isinstance(child, Node) and child.tag in _ENCRYPT_SUBTYPES:
            return child.tag
    return None


def identity_change_target(node: Node) -> JID | None:
    """The JID whose identity changed, or ``None`` if this is not that node.

    Shape::

        <notification type="encrypt" from="<jid>"><identity .../></notification>

    A ``type="encrypt"`` notification **from the server** is the prekey-count
    notice and carries no ``<identity>``; only a peer-sent one with an
    ``<identity>`` child means "this user's keys changed".
    """
    if not isinstance(node, Node) or node.tag != "notification":
        return None
    if node.attributes.get("type") != ENCRYPT_NOTIFICATION:
        return None
    sender = node.attributes.get("from")
    if not isinstance(sender, JID) or not sender.user:
        return None
    children = node.content if isinstance(node.content, list) else []
    if not any(isinstance(c, Node) and c.tag == "identity" for c in children):
        return None
    return sender


def _ib_event(node: Node) -> InboundEvent:
    """Classify one ``<ib>`` node.

    ``offline_preview`` reports the queue depth before replay, ``offline``
    reports that replay finished.  Other children (``edge_routing``,
    ``thread_metadata``, ``dirty``) are preserved on the returned node but carry
    no interpreted semantics.
    """
    children = [c for c in (node.content if isinstance(node.content, list) else [])
                if isinstance(c, Node)]
    for child in children:
        if child.tag == "offline_preview":
            return OfflineSyncPreview(
                total=_int_attribute(child, "count"),
                messages=_int_attribute(child, "message"),
                receipts=_int_attribute(child, "receipt"),
                notifications=_int_attribute(child, "notification"),
                raw_node=node,
            )
        if child.tag == "offline":
            return OfflineSyncCompleted(
                count=_int_attribute(child, "count"),
                raw_node=node,
            )
    return InboundIB(child_tags=tuple(c.tag for c in children), raw_node=node)


def _optional_timestamp(value: object) -> int | None:
    """Parse ``t`` for an undecryptable node without ever raising."""
    try:
        return _timestamp(value)
    except ReceiveNodeError:
        return None


def _int_attribute(node: Node, name: str) -> int:
    """Read a non-negative integer attribute, defaulting to 0."""
    value = node.attributes.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _optional_int(value: object) -> int:
    """Parse an integer attribute without ever raising (reference ``OptionalInt``).

    Decoded attributes are strings (the codec reads them with ``as_string``),
    but tests and other callers may pass an ``int``.  Anything unparseable is
    0, which is what the reference does for a missing ``count``.
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, str):
        try:
            return max(int(value), 0)
        except ValueError:
            return 0
    return 0


#: Receipt ``type`` values that mean "the peer read this".
READ_RECEIPT_TYPES = ("read", "read-self", "played")

#: Receipt types that are statements about delivery but are **not** delivered
#: content: a retry request and a server error are protocol mechanics.
NON_DELIVERY_RECEIPT_TYPES = ("retry", "server-error")


def receipt_message_ids(node: Node) -> tuple[str, ...]:
    """The message ids a receipt refers to.

    The ``id`` attribute names the first message; a ``<list>`` child carries the
    rest as ``<item id=…/>``.
    """
    main = node.attributes.get("id")
    ids: list[str] = [main] if isinstance(main, str) and main else []
    children = node.content if isinstance(node.content, list) else []
    for child in children:
        if not isinstance(child, Node) or child.tag != "list":
            continue
        for item in child.content if isinstance(child.content, list) else []:
            if isinstance(item, Node) and item.tag == "item":
                value = item.attributes.get("id")
                if isinstance(value, str) and value:
                    ids.append(value)
    return tuple(ids)


def _receipt_event(node: Node) -> ReadReceipt | DeliveryReceipt | None:
    """Map one inbound ``<receipt>`` to a public event, or ``None``.

    Read receipts and delivery receipts are different statements and are never
    conflated; a retry request or a server error is neither.
    """
    receipt_type = node.attributes.get("type")
    receipt_type = receipt_type if isinstance(receipt_type, str) else None
    if receipt_type in NON_DELIVERY_RECEIPT_TYPES:
        return None
    sender = node.attributes.get("from")
    user = sender.user if isinstance(sender, JID) else ""
    timestamp = _optional_timestamp(node.attributes.get("t"))
    ids = receipt_message_ids(node)
    common = {
        "thread_id": user,
        "sender_id": user,
        "timestamp": utc_from_unix(timestamp),
        "message_ids": ids,
        "is_e2ee": True,
    }
    if receipt_type in READ_RECEIPT_TYPES:
        return ReadReceipt(**common)
    return DeliveryReceipt(**common)


def _undecryptable_event(
    *,
    message_id: str | None,
    sender: JID | None,
    timestamp: int | None,
    reason: UndecryptableReason,
    signal_type: Literal["msg", "pkmsg"] | None = None,
    error: BaseException | None = None,
    retry_count: int | None = None,
) -> UndecryptableEvent:
    """Build the public event mirroring one undecryptable outcome.

    ``error`` is reduced to the exception's *class name*: an event may be logged
    or stored, and neither a message nor a traceback belongs in it.
    """
    user = sender.user if isinstance(sender, JID) else ""
    return UndecryptableEvent(
        thread_id=user,
        sender_id=user,
        timestamp=utc_from_unix(timestamp),
        message_id=message_id,
        reason=reason,
        signal_type=E2EESignalType(signal_type) if signal_type is not None else None,
        error=type(error).__name__ if error is not None else None,
        retry_count=retry_count,
    )


class E2EEReceiver:
    """Inbound lifecycle for one already-demultiplexed event stream.

    Transport ownership stays upstream: the receiver calls neither
    ``transport.receive()`` nor ``transport.close()``, so
    ``AsyncRequestCoordinator`` remains the only reader of the socket.

    Every inbound node is classified rather than discarded (see
    :data:`InboundEvent`).  Message-class nodes are fully processed; the
    non-message classes are acknowledged or surfaced without being interpreted.

    ``send`` is the fire-and-forget write seam used for the reference's
    acknowledgements and delivery receipts.  When it is ``None`` the receiver
    still classifies and returns events but sends nothing, which keeps the
    offline/unit path unchanged.  A failed write propagates and leaves the
    stanza at the head so a retry re-attempts it.

    Retry policy is explicit, not implied by the exception type alone: a
    deterministic failure is consumed and raised once, while a transient failure
    (only durable-storage recovery, today) keeps the stanza for at most
    :data:`MAX_STANZA_ATTEMPTS` automatic attempts before it is abandoned with a
    :class:`ReceiveStanzaAbandonedError` (see :meth:`receive`).  Successful crypto
    is cached across persistence retries.  Commits are NOT atomic: session,
    identity and prekey removal are separate durable operations.  A failure may
    leave a session committed without its identity or with a retained prekey.
    Cancellation likewise cannot undo an already completed store operation.
    Use one receiver per store writer; the lock is instance-local.

    A Signal decrypt failure is neither of those: it is answered on the wire
    (retry receipt + ``ack 0``), the stanza is consumed,
    and :class:`UndecryptableMessage` is returned with reason
    ``"decrypt_failed"``.  Retry counts are tracked per message id in memory,
    capped at :data:`MAX_RETRY_RECEIPTS`, and recovered from the incoming
    ``<enc count>`` attribute after a restart.  Identity rejections stay
    terminal: this client pins identities and does not implement the
    reference's clear-and-retry policy, so a retry could not change the result.
    """

    def __init__(self, events: ReceiveEventSource, keystore: KeyStore,
                 *, send: NodeSender | None = None, rng=curve.default_rng,
                 own_user: str | None = None,
                 on_device_list_changed=None) -> None:
        self.events = events
        self.keystore = keystore
        self.send = send
        self._rng = rng
        #: This account's user id, when known.  A device-list notification whose
        #: sender matches is about *our own* devices, which the client answers by
        #: notifying recent participants (``MAWTaskDefinitions``
        #: ``notifyDeviceRegistration``).  ``None`` disables that classification.
        self.own_user = own_user
        #: Called with the owner JID after a device-list notification has been
        #: applied to storage.  The send path keeps its own in-memory directory
        #: cache, which would otherwise keep serving the pre-notification list.
        self.on_device_list_changed = on_device_list_changed
        self._lock = asyncio.Lock()
        self._pending: deque[_PendingStanza] = deque()
        self._retry_counts: dict[str, int] = {}
        self._retry_order: deque[str] = deque()
        self._closed = False

    async def close(self) -> None:
        """Stop accepting work.

        Deliberately non-blocking: the receiver does not own the event source or
        the transport, so closing must not wait for an in-flight ``receive()``.
        Cancelling that task (or closing the connection) is the caller's job.
        """
        self._closed = True
        self._pending.clear()
        self._retry_counts.clear()
        self._retry_order.clear()

    async def receive(self) -> InboundEvent:
        """Return the next classified inbound event.

        Failure handling is explicit rather than implied by "an exception was
        raised", because a consumer that simply calls ``receive()`` again must
        not be able to spin:

        * A **deterministic** failure (an exception whose ``retryable`` flag is
          false: malformed stanza, unsupported envelope, invalid application
          protobuf, unknown subprotocol, or an identity rejection) has already
          emitted its reference nack inside :meth:`_process` where one applies.
          The stanza is consumed and the exception is raised **once**; the next
          call moves on to the following stanza.
        * A **Signal decrypt failure** is not raised.  The stanza is answered
          with a retry receipt + ``ack 0``, consumed, and returned as an
          :class:`UndecryptableMessage` with reason ``"decrypt_failed"``; its
          remaining ``<enc>`` siblings (if any) are dropped with it, matching
          the reference's early return.
        * A **transient** failure (``retryable``: durable storage that can
          recover) keeps the stanza at the head so an explicit retry can resume
          it, but only for :data:`MAX_STANZA_ATTEMPTS` automatic attempts.  After
          that the stanza is consumed and a
          :class:`ReceiveStanzaAbandonedError` is raised instead, so the caller
          can tell abandonment from a plain retry.  Abandonment after a storage
          failure means the stanza is **not** persisted and gets **no delivery
          receipt**.
        * Anything that is not an :class:`E2EEReceiveError` is a bug or a
          transport write failure: it propagates unchanged with the stanza
          retained, and is never classified as protocol outcome.
        """
        async with self._lock:
            if self._closed:
                raise ReceiveClosedError("receiver is closed")
            while True:
                if self._pending:
                    stanza = self._pending[0]
                    try:
                        result = await self._process(stanza)
                    except E2EEReceiveError as exc:
                        raise self._settle_failure(stanza, exc) from exc
                    if self._pending and self._pending[0] is stanza:
                        self._pending.popleft()
                    return result
                event = await self.events.next_event()
                node = event.node
                if not isinstance(node, Node):
                    raise ReceiveNodeError("decoded value is not a binary node")
                if node.tag == "message":
                    prepared = await self._prepare_message(node)
                    if prepared is not None:
                        return prepared
                    continue
                return await self._handle_non_message(node)

    def _settle_failure(
        self, stanza: _PendingStanza, error: E2EEReceiveError
    ) -> E2EEReceiveError:
        """Decide whether a failed stanza stays at the head, and what to raise.

        Consumes the stanza unless the failure is classified retryable *and* the
        automatic attempt budget is not exhausted.  The failure is never
        swallowed: the caller raises whatever this returns.

        * terminal failure → stanza consumed, the original error is re-raised;
        * retryable, budget left → stanza retained, the original error is raised;
        * retryable, budget exhausted → stanza consumed and a
          :class:`ReceiveStanzaAbandonedError` carrying the original error is
          raised instead, so abandonment is distinguishable from a plain retry.
        """
        stanza.attempts += 1
        retryable = bool(getattr(error, "retryable", False))
        if retryable and stanza.attempts < MAX_STANZA_ATTEMPTS:
            return error
        if self._pending and self._pending[0] is stanza:
            self._pending.popleft()
        if retryable:
            return ReceiveStanzaAbandonedError(
                error,
                message_id=stanza.message_id,
                sender=stanza.sender,
                attempts=stanza.attempts,
            )
        return error

    async def _apply_device_notification(self, node: Node):
        """Apply a ``type="fbid:devices"`` notification to stored device state.

        The notification carries the account's *complete* current device list,
        so applying it replaces what we hold for that owner rather than merging
        — that is what the browser client does (``updateUserDevicesInfo`` and a
        full device-list replacement).
        Replacing is what lets a removed device disappear.

        Best-effort: a malformed notification or a storage failure must not
        abort the receive loop, because the stanza has already been acked.
        Returns the parsed list, or ``None`` when this is not a device
        notification or it could not be applied.
        """
        try:
            observed = parse_device_notification(node)
        except Exception:  # noqa: BLE001 - malformed notification is not fatal
            return None
        if observed is None:
            return None
        try:
            await self.keystore.clear_devices(observed.owner.user)
            for entry in observed.devices:
                info = {"dhash": observed.dhash}
                if entry.identity_key is not None:
                    info["identity"] = entry.identity_key.hex()
                if observed.icdc is not None and observed.icdc.seq is not None:
                    info["icdc_seq"] = str(observed.icdc.seq)
                await self.keystore.put_device_info(
                    observed.owner.user, entry.device_id, info
                )
        except Exception:  # noqa: BLE001 - storage failure is not fatal here
            return observed
        # Invalidate any send-side cache for this owner.  Best-effort: a failing
        # callback must not break the receive loop.
        callback = self.on_device_list_changed
        if callback is not None:
            try:
                result = callback(observed.owner)
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001
                pass
        return observed

    async def _purge_peer_state(self, user: str) -> int:
        """Delete every session and identity recorded for ``user``.

        Matches the reference's ``DeleteAllIdentities``/``DeleteAllSessions``
        on the identity-change path.  Addresses are ``user`` or ``user_device``
        (and ``user_agent`` with the agent suffix), so matching is on the user
        prefix rather than a single exact address.

        Best-effort per entry: a storage failure on one address must not stop
        the rest, and must not abort the receive loop.
        """
        if not isinstance(user, str) or not user:
            raise ReceiveNodeError("identity change names no user")
        removed = 0
        addresses = await self.keystore.session_addresses()
        for address in addresses:
            # Signal addresses are "name:device"; the name is the user, with
            # "_<agent>" appended when an agent is present.
            name = address.rsplit(":", 1)[0]
            if name == user or name.startswith(f"{user}_"):
                await self.keystore.delete_session(address)
                await self.keystore.delete_identity(address)
                removed += 1
        return removed

    async def _emit(self, node: Node) -> None:
        """Fire-and-forget write of one acknowledgement/receipt node."""
        if self.send is not None:
            await self.send(node)

    async def _undecryptable(
        self,
        stanza: _PendingStanza,
        kind: Literal["msg", "pkmsg"],
        error: ReceiveSignalError,
        device: DeviceRecord | None,
    ) -> UndecryptableMessage:
        """Answer a Signal decrypt failure the way the reference does.

        Sends the retry receipt and ``ack 0``, drops the
        message's remaining ``<enc>`` siblings (the reference returns from its
        child loop), and returns the classifying event.  The stanza is consumed
        by the caller, so a decrypt failure never wedges the queue.

        **Resumable.**  The count decision, key generation and receipt are taken
        once per stanza and cached on it.  A transport write failure propagates
        out of :meth:`receive` with the stanza retained (R2 behaviour); the next
        attempt re-enters here, finds ``retry_decided`` set, and resumes with the
        *same* count and the *same* receipt instead of minting a second key and
        advancing the counter again.  Each write is individually guarded, so a
        receipt that already reached the peer is never re-sent, and ``ack 0``
        still follows a receipt that succeeded on an earlier attempt.

        The retry receipt is skipped once :data:`MAX_RETRY_RECEIPTS` is reached,
        but ``ack 0`` is always sent: it stops redelivery without asking the
        sender to try again.
        """
        node = stanza.node or stanza.child
        if not stanza.retry_decided:
            # Flag first: if anything below raises, the stanza must not take a
            # second count or a second key on the next attempt.
            stanza.retry_decided = True
            stanza.retry_count = self._retry_attempt_count(stanza, device)
            if stanza.retry_count is not None:
                stanza.retry_receipt = await self._build_retry_receipt(stanza, device)
        if stanza.retry_receipt is not None and not stanza.retry_sent:
            await self._emit(stanza.retry_receipt)
            stanza.retry_sent = True
        if not stanza.ack_sent:
            await self._emit(build_ack(node))
            stanza.ack_sent = True
        self._drop_siblings(stanza)
        retry_count = (
            stanza.retry_count
            if stanza.retry_sent and self.send is not None else None
        )
        return UndecryptableMessage(
            message_id=stanza.message_id,
            sender=stanza.sender,
            timestamp=stanza.timestamp,
            reason="decrypt_failed",
            unavailable_type=None,
            raw_node=node,
            signal_type=kind,
            error=error,
            # Report a receipt only when one was actually written: with no
            # write seam the receiver stays silent (offline/unit path).
            retry_count=retry_count,
            event=_undecryptable_event(
                message_id=stanza.message_id,
                sender=stanza.sender,
                timestamp=stanza.timestamp,
                reason=UndecryptableReason.DECRYPT_FAILED,
                signal_type=kind,
                error=error,
                retry_count=retry_count,
            ),
        )

    def _retry_attempt_count(
        self, stanza: _PendingStanza, device: DeviceRecord | None
    ) -> int | None:
        """Take this stanza's retry count exactly once, or None to skip the receipt.

        Only called while ``retry_decided`` is unset, so the counter advances at
        most once per stanza regardless of how many times a transport write is
        retried.  ``None`` means "ack only": no local device to name in the
        receipt, a stanza that is not part of a ``<message>`` node, or the
        reference's cap already reached.
        """
        if device is None or stanza.node is None or stanza.node.tag != "message":
            return None
        count = self._next_retry_count(
            stanza.message_id,
            _optional_int(stanza.child.attributes.get("count")),
        )
        return count if count < MAX_RETRY_RECEIPTS else None

    async def _build_retry_receipt(
        self, stanza: _PendingStanza, device: DeviceRecord
    ) -> Node | None:
        """Build (and key) the receipt for the decided attempt, once.

        Best-effort in the same places as the reference: a key bundle that
        cannot be produced omits the child, and a receipt
        that cannot be built at all degrades to ``ack 0`` rather than looping
        forever on an unbuildable node.
        """
        node = stanza.node or stanza.child
        try:
            keys = await self._retry_keys(device) if stanza.retry_count > 1 else None
            return build_retry_receipt(
                node,
                retry_count=stanza.retry_count,
                registration_id=device.registration_id,
                keys=keys,
            )
        except ValueError:
            return None

    async def _replayed(
        self, stanza: _PendingStanza, kind: Literal["msg", "pkmsg"], error: OldCounterError
    ) -> UndecryptableMessage:
        """Consume a message whose counter is older than the receiver chain.

        The reference treats ``ErrOldCounter`` as an already-processed message:
        it logs, ``continue``s the child loop and still sends the delivery
        receipt (and the deferred receipt block).  No retry
        receipt and no ``ack 0`` are emitted — asking the sender to re-send bytes
        it already delivered would only produce another replay.
        """
        node = stanza.node or stanza.child
        more_children = len(self._pending) > 1 and self._pending[1].node is stanza.node
        if not stanza.receipt_sent and not more_children:
            await self._emit(build_message_receipt(node))
            stanza.receipt_sent = True
        return UndecryptableMessage(
            message_id=stanza.message_id,
            sender=stanza.sender,
            timestamp=stanza.timestamp,
            reason="replay",
            unavailable_type=None,
            raw_node=node,
            signal_type=kind,
            error=error,
            retry_count=None,
            event=_undecryptable_event(
                message_id=stanza.message_id,
                sender=stanza.sender,
                timestamp=stanza.timestamp,
                reason=UndecryptableReason.REPLAY,
                signal_type=kind,
                error=error,
            ),
        )

    async def _retry_keys(self, device: DeviceRecord) -> Node | None:
        """Generate the ``<keys>`` bundle for a second-or-later retry receipt.

        The one-time prekey is stored locally so a ``pkmsg`` that uses it can be
        decrypted; it travels to the peer inside the receipt, so no server
        upload is involved.

        The record is stored ``uploaded=True``, matching the reference's
        prekey generator (called with ``markUploaded=true``).  That flag is
        what keeps a key handed to one peer out of the normal upload pool:
        ``uploaded=False`` rows are exactly what `getUnuploadedPreKeysQuery`
        selects for the next batch.  Without it the same key could be
        advertised to the server and then consumed by a different peer.

        Best-effort, mirroring the reference: any failure
        omits the whole child rather than failing the receive.
        """
        try:
            signed = await self.keystore.get_signed_prekey(device.signed_prekey_id)
            if signed is None:
                return None
            prekey_id = await self.keystore.allocate_prekey_id()
            pair = curve.KeyPair.generate(self._rng)
            record = OneTimePreKey(
                prekey_id=prekey_id,
                private_key=pair.private_key,
                public_key=pair.serialized_public(),
                uploaded=True,
            )
            await self.keystore.insert_prekeys([record])
            return build_retry_keys(
                identity_public_key=device.identity_public_key,
                prekey_id=record.prekey_id,
                prekey_public_key=record.public_key,
                signed_prekey_id=signed.signed_prekey_id,
                signed_prekey_public_key=signed.public_key,
                signed_prekey_signature=signed.signature,
            )
        except Exception:  # noqa: BLE001 - the receipt is still valid without keys
            return None

    def _next_retry_count(self, message_id: str, incoming: int) -> int:
        """Advance the retry counter for one message id.

        The first failure of a message that arrives with ``<enc count=N>`` is
        treated as ``N + 1``, which recovers the history across a restart.
        """
        count = self._retry_counts.get(message_id, 0) + 1
        if count == 1 and incoming > 0:
            count = incoming + 1
        if message_id not in self._retry_counts:
            self._retry_order.append(message_id)
        self._retry_counts[message_id] = count
        while len(self._retry_order) > RETRY_TRACKING_LIMIT:
            evicted = self._retry_order.popleft()
            self._retry_counts.pop(evicted, None)
        return count

    def _drop_siblings(self, stanza: _PendingStanza) -> None:
        """Consume the other ``<enc>`` stanzas of the message that just failed.

        The reference processes one message node in a single pass and returns
        on the first decrypt error, so later children of the
        same node are never attempted.  Ordering of unrelated stanzas is kept.
        """
        if stanza.node is None or not self._pending:
            return
        self._pending = deque(
            entry for entry in self._pending
            if entry is stanza or entry.node is not stanza.node
        )

    async def _prepare_message(self, node: Node) -> InboundEvent | None:
        """Classify one ``<message>``; return an event or queue its stanzas."""
        child_tags = [
            child.tag for child in (node.content if isinstance(node.content, list) else [])
            if isinstance(child, Node)
        ]
        if "unavailable" in child_tags and "enc" not in child_tags:
            unavailable = next(
                (c for c in node.content if isinstance(c, Node) and c.tag == "unavailable"),
                None,
            )
            unavailable_type = (
                unavailable.attributes.get("type") if unavailable is not None else None
            )
            # Reference acks the unavailable stanza with error 0 and performs no
            # Signal work.  request-from-phone is not
            # implemented in this milestone.
            await self._emit(build_ack(node))
            return UndecryptableMessage(
                message_id=node.attributes.get("id")
                if isinstance(node.attributes.get("id"), str) else None,
                sender=node.attributes.get("from")
                if isinstance(node.attributes.get("from"), JID) else None,
                timestamp=_optional_timestamp(node.attributes.get("t")),
                reason="unavailable",
                unavailable_type=unavailable_type
                if isinstance(unavailable_type, str) else None,
                raw_node=node,
                event=_undecryptable_event(
                    message_id=node.attributes.get("id")
                    if isinstance(node.attributes.get("id"), str) else None,
                    sender=node.attributes.get("from")
                    if isinstance(node.attributes.get("from"), JID) else None,
                    timestamp=_optional_timestamp(node.attributes.get("t")),
                    reason=UndecryptableReason.UNAVAILABLE,
                ),
            )
        try:
            stanzas = extract_message_stanzas(node)
        except ReceiveNodeError:
            # Envelope cannot be parsed: reference sends nack 487.
            await self._emit(build_ack(node, error=NACK_PARSING_ERROR))
            raise
        except ReceiveStanzaError:
            # A message with no recognised encrypted stanza: nack 488.
            await self._emit(build_ack(node, error=NACK_UNRECOGNIZED_STANZA))
            return UndecryptableMessage(
                message_id=node.attributes.get("id")
                if isinstance(node.attributes.get("id"), str) else None,
                sender=node.attributes.get("from")
                if isinstance(node.attributes.get("from"), JID) else None,
                timestamp=_optional_timestamp(node.attributes.get("t")),
                reason="unsupported_stanza",
                unavailable_type=None,
                raw_node=node,
                event=_undecryptable_event(
                    message_id=node.attributes.get("id")
                    if isinstance(node.attributes.get("id"), str) else None,
                    sender=node.attributes.get("from")
                    if isinstance(node.attributes.get("from"), JID) else None,
                    timestamp=_optional_timestamp(node.attributes.get("t")),
                    reason=UndecryptableReason.UNSUPPORTED_STANZA,
                ),
            )
        self._pending.extend(stanzas)
        return None

    async def _handle_non_message(self, node: Node) -> InboundEvent:
        """Classify a non-``<message>`` node and apply its reference lifecycle."""
        if node.tag == "notification":
            # Reference acks every notification.
            await self._emit(build_ack(node))
            changed = identity_change_target(node)
            if changed is not None:
                # The server says this user's identity changed (a re-login or a
                # re-registration on their side).  Every session and identity we
                # hold for them is now unusable: the reference deletes them all
                # so the next message re-establishes from fresh material.
                # Keeping stale state is what makes
                # a later `pkmsg` fail its MAC check with no way to recover.
                await self._purge_peer_state(changed.user)
            device_list = await self._apply_device_notification(node)
            sender = node.attributes.get("from")
            return InboundNotification(
                notification_id=node.attributes.get("id")
                if isinstance(node.attributes.get("id"), str) else None,
                sender=sender if isinstance(sender, JID) else None,
                notification_type=node.attributes.get("type")
                if isinstance(node.attributes.get("type"), str) else None,
                raw_node=node,
                encrypt_type=_encrypt_notification_type(node),
                device_list=device_list,
                own_account_change=(
                    device_list is not None
                    and isinstance(sender, JID)
                    and self.own_user is not None
                    and sender.user == self.own_user
                ),
            )
        if node.tag == "receipt":
            # Reference acks receipts too.  An ack is not a
            # receipt, so this cannot form a reply loop.
            await self._emit(build_ack(node))
            sender = node.attributes.get("from")
            receipt_type = node.attributes.get("type")
            return InboundReceipt(
                receipt_id=node.attributes.get("id")
                if isinstance(node.attributes.get("id"), str) else None,
                sender=sender if isinstance(sender, JID) else None,
                receipt_type=receipt_type if isinstance(receipt_type, str) else None,
                raw_node=node,
                retry=parse_retry_receipt(node),
                event=_receipt_event(node),
            )
        if node.tag == "ib":
            # Reference never acks <ib>.
            return _ib_event(node)
        if node.tag == "chatstate":
            # `WACreateHandleChatState` resolves NO_ACK: a chatstate stanza is
            # never acknowledged.  It carries a typing/idle/recording signal
            # (`WAHandleChatStateProtocol.parseChatStatus`).
            parsed = parse_chatstate(node)
            if parsed is not None:
                state, sender, participant = parsed
                return InboundChatState(
                    sender=sender,
                    participant=participant,
                    state=state,
                    raw_node=node,
                )
        return UnsupportedInboundNode(
            tag=node.tag,
            node_id=node.attributes.get("id")
            if isinstance(node.attributes.get("id"), str) else None,
            raw_node=node,
        )

    async def _process(
        self, stanza: _PendingStanza
    ) -> ReceivedMessage | UnsupportedApplicationMessage | UndecryptableMessage:
        if stanza.result is None:
            kind, _version, content = _validate_stanza(stanza.child)
            address = stanza.signal_address
            device = None
            try:
                device = await self.keystore.load_device()
                if device is None:
                    raise ReceivePersistenceError("no local E2EE device")
                # Parsing lives inside this block because a parse failure is a
                # *decrypt* failure (it needs the device for the retry receipt),
                # not a protobuf nack.
                parsed = self._parse(kind, content)
                record = await self.keystore.get_session(str(address))
                trusted = await self.keystore.get_identity(str(address))
                if kind == "msg" and record is None:
                    raise NoSessionError(f"no session for {address}")
                identities = InMemoryIdentityKeyStore(device.identity_key_pair(), device.registration_id)
                if trusted is not None:
                    identities.save_identity(address, trusted.identity_key)
                sessions = InMemorySessionStore()
                # Isolate all Signal mutations, including failed MAC/ratchet steps.
                record = SessionRecord.from_structure(record.to_structure()) if record else SessionRecord()
                sessions.store_session(address, record)
                prekeys = InMemoryPreKeyStore()
                signed = InMemorySignedPreKeyStore()
                already_processed = (kind == "pkmsg" and record.has_session_state(
                    parsed.message_version(), parsed.base_key))
                if kind == "pkmsg" and not already_processed:
                    signed_record = await self.keystore.get_signed_prekey(parsed.signed_pre_key_id)
                    if signed_record is None:
                        raise NoSignedPreKeyError(parsed.signed_pre_key_id)
                    signed.store_signed_pre_key(parsed.signed_pre_key_id, keys.SignedPreKeyRecord(
                        signed_record.signed_prekey_id, signed_record.created_at,
                        curve.KeyPair(signed_record.private_key, curve.parse_public(signed_record.public_key)),
                        signed_record.signature))
                    if parsed.pre_key_id is not None:
                        prekey = await self.keystore.get_prekey(parsed.pre_key_id)
                        if prekey is None:
                            raise NoOneTimeKeyError(parsed.pre_key_id)
                        prekeys.store_pre_key(parsed.pre_key_id, keys.PreKeyRecord(parsed.pre_key_id, prekey.key_pair()))
                cipher = SessionCipher(SessionBuilder(sessions, prekeys, signed, identities, address), address)
                if kind == "pkmsg":
                    plaintext = cipher.decrypt_message(parsed, self._rng)
                else:
                    plaintext = cipher.decrypt(parsed, self._rng)
            except ReceiveMalformedSignalError as exc:
                # The reference reaches this inside its DM decrypt and answers
                # with a retry receipt + `ack 0`, not a 491 nack.
                return await self._undecryptable(stanza, kind, exc, device)
            except NoSessionError as exc:
                return await self._undecryptable(
                    stanza, kind, ReceiveUnknownSessionError(str(exc)), device)
            except UntrustedIdentityError as exc:
                raise ReceiveIdentityError(str(exc)) from exc
            except OldCounterError as exc:
                return await self._replayed(stanza, kind, exc)
            except SignalError as exc:
                return await self._undecryptable(
                    stanza, kind, ReceiveSignalError(str(exc)), device)
            except E2EEReceiveError:
                raise
            except Exception as exc:
                raise ReceivePersistenceError("failed to load receive state") from exc
            try:
                envelope = decode_consumer_application(plaintext)
            except ReceiveApplicationError:
                # Decryption succeeded but the plaintext is not a valid
                # application protobuf: reference sends nack 491.
                if stanza.node is not None:
                    await self._emit(
                        build_ack(stanza.node, error=NACK_INVALID_PROTOBUF)
                    )
                raise
            stanza.record = record
            if kind == "pkmsg":
                stanza.identity = parsed.identity_key
                # Mirror the actual temporary consumption, not just wire presence.
                if not already_processed and parsed.pre_key_id is not None and prekeys.contains_pre_key(parsed.pre_key_id) is False:
                    stanza.consumed_prekey = parsed.pre_key_id
            if isinstance(envelope, UnsupportedApplicationEnvelope):
                armadillo_message = None
                if envelope.sub_protocol == "armadillo":
                    armadillo_message = decode_armadillo_message(
                        envelope.application_payload,
                        MessageContext(
                            message_id=stanza.message_id,
                            sender=stanza.sender,
                            timestamp=stanza.timestamp,
                            signal_type=kind,
                            metadata=envelope.metadata,
                        ),
                    )
                if armadillo_message is not None:
                    stanza.result = ReceivedMessage(
                        message_id=stanza.message_id,
                        sender=stanza.sender,
                        sender_address=address,
                        timestamp=stanza.timestamp,
                        text=armadillo_message.text,
                        content_type="armadillo",
                        signal_type=kind,
                        consumer_application=b"",
                        model=armadillo_message,
                        action=None,
                    )
                else:
                    # Recognised but uninterpreted subprotocol: valid content
                    # that the reference dispatches and receipts.
                    stanza.result = UnsupportedApplicationMessage(
                        message_id=stanza.message_id,
                        sender=stanza.sender,
                        sender_address=address,
                        timestamp=stanza.timestamp,
                        sub_protocol=envelope.sub_protocol,
                        sub_protocol_version=envelope.sub_protocol_version,
                        application_payload=envelope.application_payload,
                        raw_node=stanza.node or stanza.child,
                    )
            else:
                # Layer B: the consumer payload was already validated by
                # ``decode_consumer_application``, so this second parse cannot
                # fail for a new reason; it exists so the branch decode works on
                # a message object rather than on bytes.
                consumer = consumer_pb.ConsumerApplication()
                try:
                    consumer.ParseFromString(envelope.consumer_payload)
                    decoded = decode_application(
                        consumer,
                        MessageContext(
                            message_id=stanza.message_id,
                            sender=stanza.sender,
                            timestamp=stanza.timestamp,
                            signal_type=kind,
                            metadata=envelope.metadata,
                        ),
                    )
                except (DecodeError, TypeError, ValueError) as exc:
                    # A model invariant rejected a wire value.  This is an
                    # invalid application payload exactly like a malformed
                    # envelope, so it takes the same 491 nack.  Emitting it here
                    # (rather than letting the exception escape) keeps the two
                    # decode failures indistinguishable to the peer.
                    if stanza.node is not None:
                        await self._emit(
                            build_ack(stanza.node, error=NACK_INVALID_PROTOBUF)
                        )
                    raise ReceiveApplicationError(
                        "invalid application content"
                    ) from exc
                stanza.result = ReceivedMessage(
                    message_id=stanza.message_id,
                    sender=stanza.sender,
                    sender_address=address,
                    timestamp=stanza.timestamp,
                    text=envelope.text,
                    content_type=envelope.content_type,
                    signal_type=kind,
                    consumer_application=envelope.consumer_payload,
                    model=decoded.model,
                    action=decoded.event,
                )
        try:
            # A first-use identity has no separate read-only policy query in
            # KeyStore. Commit it first so a REJECTED/CHANGED result cannot
            # leave a durable session for an identity the store refused.
            # This remains non-atomic: an accepted identity may outlive a
            # later session-write failure, and retries resume by phase.
            if stanza.identity is not None and stanza.phase == 0:
                outcome = await self.keystore.save_identity(str(stanza.signal_address), stanza.identity)
                if outcome.status in (IdentitySaveStatus.REJECTED, IdentitySaveStatus.CHANGED):
                    raise ReceiveIdentityError("remote identity rejected or changed")
                stanza.phase = 1
            if stanza.phase == 0 or stanza.phase == 1:
                await self.keystore.put_session(str(stanza.signal_address), stanza.record)
                stanza.phase = 2
            if stanza.phase == 2:
                if stanza.consumed_prekey is not None:
                    await self.keystore.remove_prekey(stanza.consumed_prekey)
                stanza.phase = 3
        except ReceiveIdentityError:
            raise
        except Exception as exc:
            raise ReceivePersistenceError("failed to persist receive state") from exc
        # Reference acknowledges only after decrypt + persist + dispatch,
        # with a delivery receipt rather than an <ack>.
        # One receipt per *message node*, not per <enc> child: the reference
        # sends it once, after its child loop.
        more_children = (
            len(self._pending) > 1 and self._pending[1].node is stanza.node
        )
        if not stanza.receipt_sent and not more_children:
            await self._emit(build_message_receipt(stanza.node or stanza.child))
            stanza.receipt_sent = True
        return stanza.result

    @staticmethod
    def _parse(kind: str, raw: bytes) -> SignalMessage | PreKeySignalMessage:
        """Parse the Signal wire message.

        A parse failure is classified as :class:`ReceiveMalformedSignalError`,
        a decrypt failure, because that is where the reference hits it: while
        parsing a ``pkmsg`` or ``msg`` body, whose error flows into the
        retry-receipt branch.  It is *not* the protobuf failure that maps to
        nack 491, which is decided after a successful decrypt.
        """
        try:
            return PreKeySignalMessage.from_bytes(raw) if kind == "pkmsg" else SignalMessage.from_bytes(raw)
        except SignalError as exc:
            raise ReceiveMalformedSignalError("malformed Signal wire message") from exc


__all__ = [
    "E2EEReceiveError", "ReceiveUnpackError", "ReceiveNodeError",
    "ReceiveStanzaError", "ReceiveUnsupportedError", "ReceiveSignalError",
    "ReceiveUnknownSessionError", "ReceiveMalformedSignalError",
    "ReceiveIdentityError",
    "ReceiveApplicationError", "ReceivePersistenceError", "ReceiveClosedError",
    "ReceiveStanzaAbandonedError",
    "ReceivedMessage", "UnsupportedApplicationMessage", "UndecryptableMessage",
    "InboundChatState", "InboundNotification", "InboundReceipt", "OfflineSyncPreview",
    "OfflineSyncCompleted", "InboundIB", "UnsupportedInboundNode", "InboundEvent",
    "ConsumerEnvelope", "UnsupportedApplicationEnvelope",
    "RECOGNIZED_SUB_PROTOCOLS", "MAX_STANZA_ATTEMPTS",
    "MAX_RETRY_RECEIPTS", "RETRY_TRACKING_LIMIT",
    "ReceiveEventSource", "NodeSender", "E2EEReceiver",
    "signal_address_for_jid", "extract_message_stanzas",
    "decode_consumer_application", "build_ack", "build_message_receipt",
    "build_retry_receipt", "build_retry_keys", "DEVICE_IDENTITY_PLACEHOLDER",
    "build_read_receipt", "receipt_message_ids", "identity_change_target",
    "NACK_PARSING_ERROR", "NACK_UNRECOGNIZED_STANZA", "NACK_INVALID_PROTOBUF",
]
