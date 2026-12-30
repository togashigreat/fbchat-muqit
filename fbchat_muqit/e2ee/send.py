"""Offline deterministic E2EE one-to-one send coordinator."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import secrets
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal, Mapping, Protocol

from google.protobuf.message import DecodeError

from .armadillo.proto.waConsumerApplication import WAConsumerApplication_pb2 as consumer_pb
from .armadillo.proto.waMsgApplication import WAMsgApplication_pb2 as application_pb
from .armadillo.proto.waMsgTransport import WAMsgTransport_pb2 as transport_pb
from .armadillo.proto.waArmadilloApplication import WAArmadilloApplication_pb2 as armadillo_pb
from .armadillo.proto.waArmadilloXMA import WAArmadilloXMA_pb2 as xma_pb
from .armadillo.proto.waMediaTransport import WAMediaTransport_pb2 as media_pb
from .signal import curve, keys
from .signal.errors import NoSessionError, SignalError, UntrustedIdentityError
from .signal.protocol import PreKeySignalMessage, SignalAddress, SignalMessage
from .signal.record import SessionRecord
from .signal.session import (
    InMemoryIdentityKeyStore,
    InMemoryPreKeyStore,
    InMemorySessionStore,
    InMemorySignedPreKeyStore,
    SessionBuilder,
    SessionCipher,
)
from .store.keystore import KeyStore, KeyStoreError
from .store.records import IdentitySaveStatus
from .transport.codec import BinaryCodecError, encode
from .transport.node import JID, Node
from .transport.websocket import NoiseWebSocketTransport
from ..utils.utils import generate_offline_threading_id


class E2EESendError(Exception):
    """Base class for offline E2EE send failures."""


class SendApplicationError(E2EESendError):
    """The consumer/application envelope is invalid."""


class SendSignalError(E2EESendError):
    """Signal session creation or encryption failed."""


class SendIdentityError(E2EESendError):
    """Remote identity policy rejected the send."""


class SendPersistenceError(E2EESendError):
    """Durable send state could not be committed."""


class SendNodeError(E2EESendError):
    """The outbound binary node could not be constructed or encoded."""


class SendTransportError(E2EESendError):
    """The encoded node could not be handed to the Noise transport."""


class SendRejectedError(E2EESendError):
    """The server returned a correlated response with a non-zero ``error``."""

    def __init__(self, ack: "ServerAck", message_id: str) -> None:
        super().__init__(f"server rejected message {message_id} (error={ack.error})")
        self.ack = ack
        self.message_id = message_id


class SendResponseError(E2EESendError):
    """A correlated response arrived but could not be interpreted."""


#: How long to wait for the server response to one message.  The reference
#: waits on a caller-supplied context; this is the equivalent deadline.
DEFAULT_SEND_RESPONSE_TIMEOUT = 30.0


def _default_padding() -> bytes:
    count = secrets.randbelow(16)
    count = count if count else 15
    return bytes((count,)) * count


def _cancelled_by_caller() -> bool:
    """True when the *current task* was cancelled rather than a shielded future.

    ``AsyncRequestCoordinator.request`` shields its pending future, so caller
    cancellation and a future cancelled by ``coordinator.close()`` both surface
    as ``CancelledError``.  Only the former sets the task's cancellation count.
    """
    task = asyncio.current_task()
    cancelling = getattr(task, "cancelling", None)
    return bool(cancelling is not None and cancelling())


@dataclass(frozen=True, slots=True)
class SendProviders:
    """Deterministic value providers used by the send coordinator."""

    #: Messenger message IDs are decimal offline-threading IDs, not arbitrary
    #: strings.  They are generated as an offline threading id and serialized
    #: as a base-10 integer.  A live A -> C send with this format was
    #: acknowledged by Messenger with `<ack class="message" id="<same id>">`
    #: and the recipient displayed the plaintext.
    message_id: Callable[[], str] = generate_offline_threading_id
    franking_key: Callable[[], bytes] = lambda: secrets.token_bytes(32)
    trace_request_id: Callable[[], bytes] = lambda: uuid.uuid4().bytes
    padding: Callable[[], bytes] = _default_padding


@dataclass(frozen=True, slots=True)
class ServerAck:
    """The server's correlated response to one outbound message.

    The reference reads ``server_id``, ``t``, ``error``
    and ``phash`` from whichever ``<iq>``/``<ack>`` node carries the message id,
    and treats a *missing* attribute as absent rather than as an error.  This
    model mirrors that: every optional field is ``None`` when the wire omitted
    it, and :attr:`accepted` is True for both an absent and a zero ``error``.

    ``raw_node`` keeps the decoded response so nothing on the wire is lost;
    it is excluded from equality and repr so ACK logging never echoes payloads.
    """

    id: str
    node_tag: str
    error: int | None = None
    server_id: int | None = None
    timestamp: int | None = None
    participant_hash: str | None = None
    from_jid: str | None = None
    message_class: str | None = None
    raw_node: Node | None = field(default=None, compare=False, repr=False)

    @property
    def accepted(self) -> bool:
        """True when the response carried no error, or an explicit zero."""
        return self.error in (None, 0)


_RESPONSE_TAGS = frozenset({"ack", "iq"})


def _parse_int(value: object, *, field_name: str) -> int | None:
    """Parse an optional integer attribute; absent -> ``None``.

    A present but non-numeric value is a protocol error, not an absence: it is
    never silently downgraded to ``None`` (which would read as success).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise SendResponseError(f"server response {field_name} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit() or (text[:1] in "+-" and text[1:].isdigit()):
            return int(text)
    raise SendResponseError(f"server response {field_name} must be an integer")


def _lenient_int(value: object) -> int | None:
    """Parse a diagnostic-only integer attribute, dropping unusable values.

    ``server_id`` and ``t`` never influence acceptance, so a malformed value is
    preserved on ``raw_node`` instead of failing the send.
    """
    try:
        return _parse_int(value, field_name="attribute")
    except SendResponseError:
        return None


def _text(value: object) -> str | None:
    """Render a wire attribute that may decode to ``JID`` or ``str``."""
    if isinstance(value, str):
        return value or None
    if isinstance(value, JID):
        return f"{value.user}@{value.server}" if value.user else value.server
    return None


def parse_server_ack(node: Node, *, expected_id: str | None = None) -> ServerAck:
    """Build a :class:`ServerAck` from a correlated response node.

    Accepts both tags the reference correlates on (``ack`` and ``iq``).  When
    ``expected_id`` is given the response id must match it exactly; the
    coordinator already correlates by id, so a mismatch here means the seam
    returned something it was not asked for.
    """
    if not isinstance(node, Node):
        raise SendResponseError("server response must be a Node")
    if node.tag not in _RESPONSE_TAGS:
        raise SendResponseError(f"unexpected server response tag {node.tag!r}")
    attributes = node.attributes
    response_id = attributes.get("id")
    if not isinstance(response_id, str) or not response_id:
        raise SendResponseError("server response carries no string id")
    if expected_id is not None and response_id != expected_id:
        raise SendResponseError("server response id does not match the sent message")
    return ServerAck(
        id=response_id,
        node_tag=node.tag,
        error=_parse_int(attributes.get("error"), field_name="error"),
        server_id=_lenient_int(attributes.get("server_id")),
        timestamp=_lenient_int(attributes.get("t")),
        participant_hash=_text(attributes.get("phash")),
        from_jid=_text(attributes.get("from")),
        message_class=_text(attributes.get("class")),
        raw_node=node,
    )


class RequestSeam(Protocol):
    """Send one node and return its correlated response.

    ``E2EEConnection.request`` satisfies this: it is backed by
    :class:`~fbchat_muqit.e2ee.coordinator.AsyncRequestCoordinator`, which
    registers the response waiter *before* writing and resolves it from the
    single existing receive loop.
    """

    async def __call__(self, node: Node, *, timeout: float | None = None) -> Node: ...


@dataclass(frozen=True, slots=True)
class DeviceSendResult:
    address: SignalAddress
    signal_type: Literal["msg", "pkmsg"] | None
    outcome: Literal["encrypted", "failed"]
    error: Exception | None = None


@dataclass(frozen=True, slots=True)
class SendFanoutResult:
    message_id: str
    devices: tuple[DeviceSendResult, ...]
    encoded_node: bytes | None = None
    handed_to_transport: bool = False
    server_ack: ServerAck | None = None

    @property
    def successful(self) -> bool:
        """Encryption succeeded for every device and the bytes were written.

        This deliberately keeps its pre-ACK meaning so existing callers are
        unaffected; it says nothing about the server's reply.  Use
        :attr:`acknowledged` for that.
        """
        return self.handed_to_transport and all(d.outcome == "encrypted" for d in self.devices)

    @property
    def acknowledged(self) -> bool:
        """True only when a correlated, error-free server response was observed."""
        return self.server_ack is not None and self.server_ack.accepted


@dataclass(frozen=True, slots=True)
class _EncryptedDevice:
    jid: JID
    address: SignalAddress
    signal_type: Literal["msg", "pkmsg"]
    ciphertext: bytes
    session: object
    identity: bytes


@dataclass(slots=True)
class SentMessage:
    """What a resend needs: the already-built application bytes, unchanged.

    The retry must re-encrypt the *same* application payload (franking key and
    tag included) under the *same* message id, because that is how the peer
    correlates the resend with the message it failed to decrypt.  Keeping the
    built bytes avoids re-deriving a franking key that was random per send.
    """

    message_id: str
    recipient: JID
    application_bytes: bytes
    franking_tag: bytes
    own_jid: JID | None = None
    """The sending device's own JID, so retries to sibling devices keep DSM."""
    message_type: str = "text"
    media_type: str | None = None
    """Outer stanza ``type``/``mediatype`` attributes, preserved on retries."""


def signal_address_for_jid(jid: JID) -> SignalAddress:
    if not isinstance(jid, JID) or jid.server != "msgr" or not jid.user:
        raise SendSignalError("target must be a Messenger JID")
    if isinstance(jid.device, bool) or not isinstance(jid.device, int) or jid.device < 0:
        raise SendSignalError("target device must be a non-negative integer")
    name = f"{jid.user}_{jid.agent}" if jid.agent else jid.user
    return SignalAddress(name, jid.device)


#: ``MessageApplication.SubProtocolPayload`` branches an application may use.
#: ``consumerMessage`` carries ConsumerApplication bytes; ``armadillo`` carries
#: Armadillo bytes (the XMA shares: contact card, location).
SUPPORTED_SUB_PROTOCOLS = ("consumerMessage", "armadillo")


@dataclass(frozen=True, slots=True)
class QuotedReference:
    """The message a reply quotes (``MessageApplication.Metadata.quotedMessage``).

    Messenger sends only a reference — the quoted id and its author — never a
    copy of the quoted body.  ``participant`` is a full user JID
    (``"<user_id>@msgr"``); leave it out only when the quoted author is not
    known, which some clients tolerate but Messenger's own send does not.
    """

    message_id: str
    participant: Optional[str] = None
    remote_jid: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.message_id, str) or not self.message_id:
            raise ValueError("message_id must be a non-empty str")
        for name in ("participant", "remote_jid"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"{name} must be a non-empty str or None")


def build_application_payload(
    application_bytes: bytes,
    *,
    franking_key: bytes,
    sub_protocol: str = "consumerMessage",
    sub_protocol_version: int = 1,
    quoted: Optional[QuotedReference] = None,
    is_forwarded: bool = False,
    forwarding_score: Optional[int] = None,
    readonly_metadata: Optional[str] = None,
    group_id: Optional[str] = None,
    group_size: Optional[int] = None,
    group_index: Optional[int] = None,
) -> tuple[bytes, bytes]:
    """Build deterministic MessageApplication and MessageTransport bytes.

    ``sub_protocol`` selects which ``SubProtocolPayload`` branch carries
    ``application_bytes``.  The default keeps the ConsumerApplication path
    (and validates it); ``armadillo`` carries Armadillo bytes unparsed, which
    is what Messenger's XMA shares use.

    ``quoted`` adds a reply reference and ``is_forwarded``/``forwarding_score``
    mark a forwarded message.  Both live on the same ``Metadata`` block as the
    franking fields, so a message can be a forwarded reply.
    """
    if not isinstance(application_bytes, bytes) or not application_bytes:
        raise SendApplicationError("application bytes must be non-empty")
    if not isinstance(franking_key, bytes) or len(franking_key) != 32:
        raise SendApplicationError("franking key must be 32 bytes")
    if sub_protocol not in SUPPORTED_SUB_PROTOCOLS:
        raise SendApplicationError(f"unsupported subprotocol: {sub_protocol}")
    if not isinstance(is_forwarded, bool):
        raise SendApplicationError("is_forwarded must be a bool")
    if forwarding_score is not None and (
        isinstance(forwarding_score, bool)
        or not isinstance(forwarding_score, int)
        or forwarding_score < 0
    ):
        raise SendApplicationError("forwarding_score must be a non-negative int")
    if quoted is not None and not isinstance(quoted, QuotedReference):
        raise SendApplicationError("quoted must be a QuotedReference")
    if readonly_metadata is not None and not isinstance(readonly_metadata, str):
        raise SendApplicationError("readonly_metadata must be a str or None")
    if group_id is not None and (not isinstance(group_id, str) or not group_id):
        raise SendApplicationError("group_id must be a non-empty str or None")
    for value, name in ((group_size, "group_size"), (group_index, "group_index")):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise SendApplicationError(f"{name} must be a non-negative int or None")
    if sub_protocol == "consumerMessage":
        consumer = consumer_pb.ConsumerApplication()
        try:
            consumer.ParseFromString(application_bytes)
        except (DecodeError, TypeError, ValueError) as exc:
            raise SendApplicationError("malformed ConsumerApplication") from exc
    application = application_pb.MessageApplication()
    selected = getattr(application.payload.subProtocol, sub_protocol)
    selected.payload = application_bytes
    selected.version = sub_protocol_version
    application.payload.subProtocol.futureProof = 0  # PLACEHOLDER
    metadata = application.metadata
    metadata.frankingVersion = 0
    metadata.frankingKey = franking_key
    if quoted is not None:
        reference = metadata.quotedMessage
        reference.stanzaID = quoted.message_id
        if quoted.participant is not None:
            reference.participant = quoted.participant
        if quoted.remote_jid is not None:
            reference.remoteJID = quoted.remote_jid
    if is_forwarded or forwarding_score is not None:
        metadata.isForwarded = is_forwarded
        metadata.forwardingScore = (
            forwarding_score if forwarding_score is not None else 1
        )
    elif readonly_metadata is not None:
        # Official clients write the explicit false alongside metadata.
        metadata.isForwarded = False
    if readonly_metadata is not None:
        metadata.readonlyMetadataDataclass = readonly_metadata
    if group_id is not None:
        metadata.groupID = group_id
    if group_size is not None:
        metadata.groupSize = group_size
    if group_index is not None:
        metadata.groupIndex = group_index
    application_bytes = application.SerializeToString(deterministic=True)
    tag = hmac.new(franking_key, application_bytes, hashlib.sha256).digest()
    return application_bytes, tag


def _transport_plaintext(
    message_application: bytes,
    padding: bytes,
    dsm: transport_pb.MessageTransport.Protocol.Integral.DeviceSentMessage | None,
) -> bytes:
    value = transport_pb.MessageTransport()
    value.payload.applicationPayload.payload = message_application
    value.payload.applicationPayload.version = 2
    value.payload.futureProof = 0
    value.protocol.integral.padding = padding
    value.protocol.ancillary.SetInParent()
    if dsm is not None:
        value.protocol.integral.DSM.CopyFrom(dsm)
    return value.SerializeToString(deterministic=True)


def message_node_attributes(
    consumer_application: bytes, sub_protocol: str = "consumerMessage"
) -> tuple[str, str | None]:
    """Return the outer ``<message type>`` and ``<enc mediatype>`` attributes.

    Meta's clients classify a stanza as media at the transport layer as well as
    inside the encrypted payload: an image is delivered with
    ``<message type="media">`` and ``<enc mediatype="image">``.  Receiving the
    same protobuf under ``type="text"`` without a media type makes Facebook
    Lite drop the attachment even though it decrypts the payload.
    """
    if sub_protocol == "armadillo":
        try:
            armadillo = armadillo_pb.Armadillo()
            armadillo.ParseFromString(consumer_application)
            if (
                armadillo.HasField("payload")
                and armadillo.payload.WhichOneof("payload") == "content"
                and armadillo.payload.content.WhichOneof("content")
                == "extendedContentMessage"
            ):
                target = armadillo.payload.content.extendedContentMessage
                if target.HasField("targetType") and target.targetType in (
                    xma_pb.ExtendedContentMessage.ExtendedContentType.MSG_CONTACT,
                    xma_pb.ExtendedContentMessage.ExtendedContentType.MSG_LOCATION_SHARING_V2,
                ):
                    return "media", "document"
        except Exception:
            pass
        return "text", None
    if sub_protocol != "consumerMessage":
        return "text", None
    consumer = consumer_pb.ConsumerApplication()
    try:
        consumer.ParseFromString(consumer_application)
    except (DecodeError, TypeError, ValueError):
        return "text", None
    if not consumer.HasField("payload") or consumer.payload.WhichOneof("payload") != "content":
        return "text", None
    content = consumer.payload.content
    branch = content.WhichOneof("content")
    if branch == "imageMessage":
        return "media", "image"
    if branch == "stickerMessage":
        return "media", "sticker"
    if branch == "audioMessage":
        return "media", "ptt"
    if branch == "documentMessage":
        return "media", "document"
    if branch == "videoMessage":
        media_type = "video"
        try:
            video = content.videoMessage.video
            transport = media_pb.VideoTransport()
            transport.ParseFromString(video.payload)
            gif = transport.ancillary.gifPlayback or transport.ancillary.HasField(
                "gifAttribution"
            )
            mimetype = transport.integral.transport.ancillary.mimetype
            if gif and not mimetype.startswith("video/"):
                media_type = "gif"
        except Exception:
            pass
        return "media", media_type
    return "text", None


def build_message_node(
    recipient: JID,
    message_id: str,
    participants: tuple[tuple[JID, str, bytes], ...],
    franking_tag: bytes,
    trace_request_id: bytes,
    *,
    message_type: str = "text",
    media_type: str | None = None,
) -> Node:
    if not isinstance(message_id, str) or not message_id:
        raise SendNodeError("message id must be non-empty text")
    if not isinstance(franking_tag, bytes) or not isinstance(trace_request_id, bytes):
        raise SendNodeError("node binary fields must be bytes")
    if not isinstance(message_type, str) or not message_type:
        raise SendNodeError("message type must be non-empty text")
    if media_type is not None and (not isinstance(media_type, str) or not media_type):
        raise SendNodeError("media type must be non-empty text or None")
    participant_nodes = []
    for jid, signal_type, ciphertext in participants:
        if signal_type not in ("msg", "pkmsg") or not ciphertext:
            raise SendNodeError("invalid encrypted participant")
        enc_attributes = {"v": "3", "type": signal_type}
        if media_type is not None:
            enc_attributes["mediatype"] = media_type
        participant_nodes.append(Node("to", {"jid": jid}, [Node(
            "enc", enc_attributes, ciphertext
        )]))
    return Node("message", {"id": message_id, "type": message_type, "to": recipient}, [
        Node("participants", content=participant_nodes),
        Node("franking", content=[Node("franking_tag", content=franking_tag)]),
        Node("trace", content=[Node("request_id", content=trace_request_id)]),
    ])


EnsureThread = Callable[[JID], Awaitable[object] | object]


class E2EESender:
    """Offline one-to-one sender over an already-connected Noise transport.

    Two write modes, chosen by whether ``request`` is supplied:

    ``request`` given (production)
        The message node is submitted through the connection's request seam,
        which registers the response waiter *before* the write and returns the
        correlated ``<ack>``.  That waiter is served by the coordinator's single
        existing receive loop; this class never reads the transport.

    ``request`` omitted (offline / unit use)
        The encoded bytes go straight to ``transport.send`` and no response is
        awaited, exactly as before.  ``server_ack`` is then ``None``.
    """

    def __init__(
        self,
        transport: NoiseWebSocketTransport,
        keystore: KeyStore,
        *,
        request: RequestSeam | None = None,
        response_timeout: float = DEFAULT_SEND_RESPONSE_TIMEOUT,
        providers: SendProviders | None = None,
        ensure_thread: EnsureThread | None = None,
        rng=curve.default_rng,
        max_sent_cache: int = 256,
    ) -> None:
        if response_timeout <= 0:
            raise ValueError("response_timeout must be positive")
        if isinstance(max_sent_cache, bool) or not isinstance(max_sent_cache, int) or max_sent_cache < 0:
            raise ValueError("max_sent_cache must be a non-negative int")
        self.transport = transport
        self.keystore = keystore
        self.request = request
        self.response_timeout = response_timeout
        self.providers = providers or SendProviders()
        self.ensure_thread = ensure_thread
        self.rng = rng
        self._lock = asyncio.Lock()
        # Recent outbound messages, newest last, so an inbound retry receipt can
        # re-encrypt one for the device that could not decrypt it.  Bounded: a
        # long-lived client must not grow this without limit.
        self._sent: "OrderedDict[str, SentMessage]" = OrderedDict()
        self._max_sent_cache = max_sent_cache

    async def send(
        self,
        recipient: JID,
        consumer_application: bytes,
        *,
        devices: tuple[JID, ...],
        own_devices: tuple[JID, ...] = (),
        bundles: Mapping[SignalAddress, keys.PreKeyBundle] | None = None,
        own_jid: JID | None = None,
        sub_protocol: str = "consumerMessage",
        sub_protocol_version: int = 1,
        quoted: "QuotedReference | None" = None,
        is_forwarded: bool = False,
        forwarding_score: int | None = None,
        readonly_metadata: str | None = None,
        group_id: str | None = None,
        group_size: int | None = None,
        group_index: int | None = None,
    ) -> SendFanoutResult:
        async with self._lock:
            if self.ensure_thread is not None:
                value = self.ensure_thread(recipient)
                if inspect.isawaitable(value):
                    await value
            message_id = self.providers.message_id()
            key = self.providers.franking_key()
            application_bytes, franking_tag = build_application_payload(
                consumer_application,
                franking_key=key,
                sub_protocol=sub_protocol,
                sub_protocol_version=sub_protocol_version,
                quoted=quoted,
                is_forwarded=is_forwarded,
                forwarding_score=forwarding_score,
                readonly_metadata=readonly_metadata,
                group_id=group_id,
                group_size=group_size,
                group_index=group_index,
            )
            message_type, media_type = message_node_attributes(
                consumer_application, sub_protocol
            )
            selected = []
            for jid in (*devices, *own_devices):
                if own_jid is not None and jid == own_jid:
                    continue
                if jid not in selected:
                    selected.append(jid)
            encrypted: list[_EncryptedDevice] = []
            results: list[DeviceSendResult] = []
            for jid in selected:
                address = signal_address_for_jid(jid)
                try:
                    item = await self._encrypt_device(
                        recipient, address, jid, application_bytes, bundles or {},
                        own_jid is not None and jid.user == own_jid.user and jid != own_jid,
                    )
                    encrypted.append(item)
                    results.append(DeviceSendResult(address, item.signal_type, "encrypted"))
                except Exception as exc:
                    results.append(DeviceSendResult(address, None, "failed", exc))
            if not encrypted or any(item.outcome == "failed" for item in results):
                return SendFanoutResult(message_id, tuple(results))
            try:
                await self._persist(encrypted)
                participants = tuple((x.jid, x.signal_type, x.ciphertext) for x in encrypted)
                node = build_message_node(
                    recipient, message_id, participants, franking_tag,
                    self.providers.trace_request_id(),
                    message_type=message_type,
                    media_type=media_type,
                )
                encoded = encode(node)
                ack = await self._submit(node, encoded, message_id)
                self._remember(SentMessage(
                    message_id, recipient, application_bytes, franking_tag,
                    own_jid, message_type, media_type,
                ))
                return SendFanoutResult(
                    message_id, tuple(results), encoded, True, ack
                )
            except (SendPersistenceError, SendIdentityError):
                raise
            except BinaryCodecError as exc:
                raise SendNodeError("failed to encode message node") from exc
            except (SendRejectedError, SendResponseError, SendTransportError):
                raise
            except Exception as exc:
                raise SendTransportError("failed to send message node") from exc

    async def _submit(
        self, node: Node, encoded: bytes, message_id: str
    ) -> ServerAck | None:
        """Write the message node and await its correlated response.

        When no request seam is configured the bytes are written directly and
        no response is awaited, which is the pre-ACK behaviour.
        """
        if self.request is None:
            await self.transport.send(encoded)
            return None
        try:
            response = await self.request(node, timeout=self.response_timeout)
        except TimeoutError:
            # The coordinator's wait_for deadline elapsed: the bytes were
            # written but no correlated response arrived in time.  This is
            # reported, not swallowed -- ``server_ack`` stays None.
            return None
        except asyncio.CancelledError:
            if _cancelled_by_caller():
                raise
            # The coordinator cancels pending futures when it closes, so this
            # path means the connection went away mid-wait, not that the caller
            # changed its mind.
            raise SendTransportError(
                "connection closed while awaiting the server response"
            ) from None
        ack = parse_server_ack(response, expected_id=message_id)
        if not ack.accepted:
            raise SendRejectedError(ack, message_id)
        return ack

    async def _encrypt_device(
        self, recipient, address, jid, application_bytes, bundles, self_device, *,
        force_bundle: bool = False,
    ):
        device = await self.keystore.load_device()
        if device is None:
            raise SendPersistenceError("no local E2EE device")
        stored = await self.keystore.get_session(str(address))
        remote = await self.keystore.get_identity(str(address))
        identity = InMemoryIdentityKeyStore(device.identity_key_pair(), device.registration_id)
        if remote is not None:
            identity.save_identity(address, remote.identity_key)
        sessions = InMemorySessionStore()
        record = SessionRecord.from_structure(stored.to_structure()) if stored else SessionRecord()
        sessions.store_session(address, record)
        prekeys = InMemoryPreKeyStore()
        signed = InMemorySignedPreKeyStore()
        builder = SessionBuilder(sessions, prekeys, signed, identity, address)
        bundle = bundles.get(address)
        if bundle is not None and (stored is None or force_bundle):
            # ``force_bundle`` is the retry path: the peer could not decrypt
            # with the existing session, so rebuild from the keys it sent.
            builder.process_bundle(bundle, self.rng)
        elif stored is None:
            raise SendSignalError(f"missing prekey bundle for {address}")
        dsm = None
        if self_device:
            destination = f"{recipient.user}@{recipient.server}"
            dsm = transport_pb.MessageTransport.Protocol.Integral.DeviceSentMessage(
                destinationJID=destination, phash=""
            )
        plaintext = _transport_plaintext(application_bytes, self.providers.padding(), dsm)
        cipher = SessionCipher(builder, address)
        message = cipher.encrypt(plaintext)
        signal_type = "pkmsg" if isinstance(message, PreKeySignalMessage) else "msg"
        return _EncryptedDevice(
            jid, address, signal_type, message.serialize(),
            sessions.load_session(address),
            sessions.load_session(address).session_state.remote_identity,
        )

    def _remember(self, record: SentMessage) -> None:
        """Keep the newest ``max_sent_cache`` sent messages for retries."""
        if self._max_sent_cache <= 0:
            return
        self._sent[record.message_id] = record
        self._sent.move_to_end(record.message_id)
        while len(self._sent) > self._max_sent_cache:
            self._sent.popitem(last=False)

    def cached_message_ids(self) -> tuple[str, ...]:
        """The message ids a retry receipt can currently be answered for."""
        return tuple(self._sent)

    async def resend_to_device(
        self,
        message_id: str,
        device: JID,
        *,
        bundle: keys.PreKeyBundle | None = None,
    ) -> bool:
        """Re-encrypt one sent message for one device and resend it.

        This is the answer to an inbound ``<receipt type="retry">``: the peer
        names a message it could not decrypt and (usually) supplies its keys.
        The application bytes and message id are reused unchanged; only the
        Signal encryption is redone, from a rebuilt session when ``bundle`` is
        given.

        Returns ``False`` when the message is not in the bounded cache (evicted,
        or sent by an earlier process), which the caller treats as "cannot
        retry".  Raises like :meth:`send` on a transport or identity failure.
        """
        async with self._lock:
            record = self._sent.get(message_id)
            if record is None:
                return False
            address = signal_address_for_jid(device)
            bundles = {address: bundle} if bundle is not None else {}
            # A retry to one of our own sibling devices is still an own-device
            # delivery and needs the DeviceSentMessage wrapper; without it the
            # sibling treats the encrypted copy as unaddressed and shows
            # "Message sent before this device was added to this conversation".
            self_device = (
                record.own_jid is not None
                and device.user == record.own_jid.user
                and device != record.own_jid
            )
            item = await self._encrypt_device(
                record.recipient, address, device, record.application_bytes,
                bundles, self_device, force_bundle=bundle is not None,
            )
            await self._persist([item])
            node = build_message_node(
                record.recipient, message_id,
                ((device, item.signal_type, item.ciphertext),),
                record.franking_tag, self.providers.trace_request_id(),
                message_type=record.message_type,
                media_type=record.media_type,
            )
            encoded = encode(node)
            await self._submit(node, encoded, message_id)
            return True

    async def _persist(self, encrypted: list[_EncryptedDevice]) -> None:
        try:
            for item in encrypted:
                outcome = await self.keystore.save_identity(str(item.address), item.identity)
                if outcome.status in (IdentitySaveStatus.REJECTED, IdentitySaveStatus.CHANGED):
                    raise SendIdentityError("remote identity rejected or changed")
                await self.keystore.put_session(str(item.address), item.session)
        except SendIdentityError:
            raise
        except Exception as exc:
            raise SendPersistenceError("failed to persist send state") from exc


__all__ = [
    "E2EESendError", "SendApplicationError", "SendSignalError",
    "SendIdentityError", "SendPersistenceError", "SendNodeError",
    "SendTransportError", "SendRejectedError", "SendResponseError",
    "SendProviders", "ServerAck", "DeviceSendResult", "SendFanoutResult",
    "E2EESender", "RequestSeam", "signal_address_for_jid",
    "build_application_payload", "build_message_node", "message_node_attributes",
    "parse_server_ack",
    "QuotedReference",
    "SentMessage",
    "DEFAULT_SEND_RESPONSE_TIMEOUT",
]
