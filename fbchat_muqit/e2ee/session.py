"""Client-owned E2EE session: store, connection, lifecycle and receive loop.

An application should not have to know the order in which the low-level pieces
are built.  This module turns an already-authenticated
:class:`~fbchat_muqit.client.Client` into a running E2EE session in one call::

    async with Client(cookies_file_path=...) as client:
        async with client.messenger.e2ee_session() as e2ee:
            print(e2ee.lifecycle_report)

What it owns, in order:

1. the device key store (default: ``$XDG_DATA_HOME/fbchat-muqit/e2ee/<fbid>.sqlite``);
2. first-run device registration, if the store has no device yet;
3. CAT acquisition and the Noise websocket connection;
4. the :class:`~fbchat_muqit.e2ee.device_lifecycle.DeviceLifecycle`, handed to
   ``activate(lifecycle=...)`` so rotation, prekey publication, generation
   expiry and the one-time peer notification run themselves;
5. the single receive loop, which feeds ``count``/``digest`` notifications to
   the lifecycle and dispatches public events through the client.

The lifecycle is deliberately *not* re-exposed as callable operations: the
whole point is that a caller never has to sequence them.
"""
from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable

from aiohttp import WSMsgType

from ..exception.errors import FBChatError
from ..logging.logger import get_logger
from ..models.attachment import AttachmentType
from ..models.enums import ChatState
from .connection import E2EEConnection
from .coordinator import EventStreamClosedError
from .device_lifecycle import DeviceLifecycle, DeviceLifecycleConfig, LifecycleReport
from .actions_send import mark_read as _mark_read, send_edit, send_reaction, send_reaction_removal, send_revoke
from .dispatch import dispatch_inbound
from .identity.cat_bootstrap import acquire_cat_from_state
from .identity.device import generate_device
from .identity.live_registration import (
    ICDC_FETCH_URL,
    ICDC_REGISTER_URL,
    LiveDeviceRegistrar,
    RegistrationState,
    StateICDCFetchTransport,
    StateICDCRegisterTransport,
    build_registration_headers,
)
from .media.types import MediaType
from .receive import E2EEReceiver, InboundNotification, InboundReceipt, ReceiveClosedError
from .retry import MAX_RETRY_COUNT, RetryReceipt
from .send_orchestration import E2EESendOrchestrator
from .store.keystore import KeyStore
from .store.records import DeviceInfo
from .store.sqlite_store import SQLiteKeyStore
from .transport.node import JID
from .transport.websocket import MessengerWebSocketConfig

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..client import Client
    from .media.service import MediaService

logger = get_logger()

#: A dispatcher-compatible event publisher: ``await sink(event_type, *args)``.
EventSink = Callable[..., Awaitable[Any]]

#: Metadata keys a stored device may use to record which account it belongs to.
#: The KeyStore treats metadata as opaque, so this is the only layer that can
#: interpret an account binding.
_ACCOUNT_METADATA_KEYS = (
    "fbid",
    "facebook_user_id",
    "user_id",
    "account_id",
    "owner_id",
)


DEFAULT_ENDPOINT = "wss://web-chat-e2ee.facebook.com/ws/chat"
DEFAULT_ORIGIN = "https://www.messenger.com"

#: One live session per account per process.  Two Noise connections on one
#: device make the server reject the second active IQ (observed live).
_RESERVED = object()
_ACTIVE_USERS: dict[str, object] = {}
_ACTIVE_LOCK = asyncio.Lock()


class E2EEError(FBChatError):
    """Base class for session-level E2EE failures."""


class E2EEAlreadyRunningError(E2EEError):
    """A session for this account is already running in this process."""


class E2EERegistrationError(E2EEError):
    """First-run device registration failed or was disabled and is required."""

    def __init__(self, message: str, *, state: RegistrationState | None = None) -> None:
        super().__init__(message)
        self.state = state


@dataclass(frozen=True, slots=True)
class E2EESessionConfig:
    """Tuning for :class:`E2EESession`.  Every default matches the client."""

    store_path: Path | None = None
    endpoint: str = DEFAULT_ENDPOINT
    origin: str = DEFAULT_ORIGIN
    #: Send the E2EE ``<presence>`` availability stanza.  The web client sends
    #: it unconditionally once connected (``fullCommsSync`` is hardcoded true),
    #: and it is **required** for chatstate delivery: live testing showed a
    #: connection that never announced presence could send typing stanzas that
    #: the peer never received.  This is separate from the Lightspeed/DGW
    #: presence that controls the contact-list dot.
    presence: bool = True
    #: Run the receive loop.  Disabling it also disables notification-driven
    #: lifecycle work; the startup pass still runs.
    receive: bool = True
    #: Run the device lifecycle at all (startup pass + background loop).
    lifecycle: bool = True
    #: Register a new device when the store is empty (first run).
    allow_registration: bool = True
    lifecycle_config: DeviceLifecycleConfig | None = None
    activate_timeout: float = 30.0
    active_iq_timeout: float = 10.0


def default_store_path(user_id: str | int, *, create: bool = True) -> Path:
    """Return the per-account store path.

    Honours ``XDG_DATA_HOME``; otherwise ``~/.local/share``.  The file holds the
    device identity, so it must be stable across runs.  ``create=False`` lets a
    caller check whether a store already exists without creating its directory.
    """
    import os

    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    directory = root / "fbchat-muqit" / "e2ee"
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{user_id}.sqlite"


def _cookie_header(session, url: str) -> str:
    from yarl import URL

    return session.cookie_jar.filter_cookies(URL(url)).output(header="", sep=";").lstrip()


class _SocketAdapter:
    """Adapt an aiohttp websocket to the transport's ``send``/``recv`` shape."""

    def __init__(self, socket) -> None:
        self.socket = socket

    async def send(self, data: bytes) -> None:
        await self.socket.send_bytes(data)

    async def recv(self):
        message = await self.socket.receive()
        if message.type is WSMsgType.BINARY:
            return bytes(message.data)
        if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING):
            return None
        raise RuntimeError("unexpected websocket message type")

    async def close(self) -> None:
        await self.socket.close()


def _registration_dispatch(state) -> Callable[..., Awaitable[Any]]:
    """Route registration URLs to the status-preserving State adapters."""
    fetch = StateICDCFetchTransport(state)
    register = StateICDCRegisterTransport(state)

    async def dispatch(url: str, form, headers):
        if url == ICDC_FETCH_URL:
            return await fetch(url, form, headers)
        if url == ICDC_REGISTER_URL:
            return await register(url, form, headers)
        raise ValueError(f"unexpected registration endpoint: {url}")

    return dispatch


class E2EESession:
    """One owned, self-running E2EE session for a logged-in client."""

    def __init__(
        self,
        client: "Client",
        *,
        store: KeyStore,
        connection: E2EEConnection,
        lifecycle: DeviceLifecycle | None,
        receiver: E2EEReceiver | None,
        orchestrator: E2EESendOrchestrator,
        user_id: str,
        receive: bool,
        device_id: int = 0,
        event_sink: EventSink | None = None,
        media_factory: Callable[[], "MediaService"] | None = None,
        owns_store: bool = True,
    ) -> None:
        self._client = client
        self._store = store
        self._connection = connection
        self._lifecycle = lifecycle
        self._receiver = receiver
        self._orchestrator = orchestrator
        self._user_id = user_id
        self._device_id = device_id
        self._receive_enabled = receive
        self._event_sink = event_sink or _client_event_sink(client)
        self._media_factory = media_factory
        self._media_service: "MediaService | None" = None
        # An injected store is transferred to the session only once connect()
        # has completed successfully.  A session built directly (tests, advanced
        # use) owns its store by default.
        self._owns_store = owns_store
        self._receive_task: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._closed = False
        self._failure: BaseException | None = None
        self._failure_event = asyncio.Event()
        self._closed_event = asyncio.Event()

    # -- construction ----------------------------------------------------

    @classmethod
    def lazy(cls, client: "Client", **kwargs) -> "_LazySession":
        """Return a handle that connects when awaited or entered.

        ``client.messenger.e2ee_session()`` uses this so constructing the handle does no
        I/O::

            async with client.messenger.e2ee_session() as e2ee: ...
            e2ee = await client.messenger.e2ee_session()
        """
        return _LazySession(client, kwargs)

    @classmethod
    async def connect(
        cls,
        client: "Client",
        *,
        store_path: str | Path | None = None,
        store: KeyStore | None = None,
        peers: Callable[[], Iterable[JID]] | None = None,
        config: E2EESessionConfig | None = None,
        # Injection seams for tests / advanced use.
        connection_factory: Callable[..., Awaitable[E2EEConnection]] | None = None,
        registrar_factory: Callable[..., LiveDeviceRegistrar] | None = None,
        cat_provider: Callable[[Any], Awaitable[Any]] | None = None,
        event_sink: EventSink | None = None,
        media_factory: Callable[[], "MediaService"] | None = None,
    ) -> "E2EESession":
        config = config or E2EESessionConfig()
        owner = getattr(client, "_client", None)
        state = owner._state if owner is not None else getattr(client, "_state", None)
        if state is None or not getattr(state, "is_logged_in", lambda: False)():
            raise E2EEError("client is not authenticated")

        user_id = str(state.user_id)
        async with _ACTIVE_LOCK:
            # The reservation is held until _close_impl() has finished every
            # teardown step.  A session that has merely *started* closing is
            # still running: a second Noise connection on one device is rejected
            # by the server, so a new session must not open until the old one is
            # fully gone.
            if _ACTIVE_USERS.get(user_id) is not None:
                raise E2EEAlreadyRunningError(
                    f"an E2EE session for {user_id} is already running in this process"
                )
            _ACTIVE_USERS[user_id] = _RESERVED  # reserve the slot before awaiting I/O

        owns_store = store is None
        opened_store: KeyStore | None = store
        connection: E2EEConnection | None = None
        session: E2EESession | None = None
        registered_new_device = False
        try:
            if opened_store is None:
                path = Path(store_path) if store_path is not None else (
                    config.store_path or default_store_path(user_id)
                )
                opened_store = await SQLiteKeyStore.create(path)

            # -- first run: register a device -----------------------------
            device = await opened_store.load_device()
            if device is not None:
                # Check an existing device before any network work.
                _verify_device_account(device, user_id)
            if device is None:
                if not config.allow_registration:
                    raise E2EERegistrationError(
                        "no E2EE device in the store and allow_registration is False"
                    )
                logger.warning(
                    "No E2EE device found for account %s; registering a new device "
                    "now. This is normal on the first run of fbchat-muqit.",
                    user_id,
                )
                cat_result = await (cat_provider or acquire_cat_from_state)(state)
                await cls._register_device(
                    state, opened_store, cat_result, registrar_factory
                )
                device = await opened_store.load_device()
                if device is None:
                    raise E2EERegistrationError(
                        "device registration reported success but no device was persisted"
                    )
                registered_new_device = True
            else:
                cat_result = await (cat_provider or acquire_cat_from_state)(state)

            # Refuse to connect with another account's device material.  Only
            # devices that recorded an account in their opaque metadata can be
            # checked; a legacy/unbound device is left alone (no re-enrolment is
            # attempted here — that is the managed-config owner's decision).
            _verify_device_account(device, user_id)

            # -- connection ------------------------------------------------
            factory = connection_factory or cls._default_connection_factory
            connection = await factory(
                state=state,
                store=opened_store,
                cat=cat_result.cat,
                endpoint=config.endpoint,
                origin=config.origin,
            )

            lifecycle = None
            if config.lifecycle:
                lifecycle = DeviceLifecycle(
                    connection.request,
                    opened_store,
                    # Only a newly registered device tells contacts its device
                    # list changed; a normal reconnect or restart must not.
                    peers=peers if registered_new_device else None,
                    config=config.lifecycle_config,
                )
            try:
                await connection.activate(
                    lifecycle_timeout=config.activate_timeout,
                    active_iq_timeout=config.active_iq_timeout,
                    lifecycle=lifecycle,
                    presence=config.presence,
                )
            except BaseException:
                await connection.close()
                raise

            orchestrator = E2EESendOrchestrator(
                request=connection.request,
                keystore=opened_store,
                transport=connection.transport,
            )

            session = cls(
                client,
                store=opened_store,
                connection=connection,
                lifecycle=lifecycle,
                receiver=None,
                orchestrator=orchestrator,
                user_id=user_id,
                receive=config.receive,
                device_id=device.device_id,
                event_sink=event_sink,
                media_factory=media_factory,
                owns_store=owns_store,
            )

            if config.receive:
                session._receiver = E2EEReceiver(
                    connection,
                    opened_store,
                    send=connection.send,
                    own_user=user_id,
                    on_device_list_changed=session._on_device_list_changed,
                )
                session._receive_task = asyncio.create_task(
                    session._receive_loop(), name="e2ee-session-receive"
                )

            async with _ACTIVE_LOCK:
                _ACTIVE_USERS[user_id] = session

            # The client may track manual sessions (non-awaiting hook).  A
            # synchronous failure rolls the whole connect back.
            _call_client_hook(client, "_remember_e2ee_session", session)

            # Successful open: an injected store is now owned by the session,
            # which closes it at teardown.  On any failure above it remains the
            # caller's.
            session._owns_store = True
            return session
        except BaseException:
            try:
                if session is not None:
                    try:
                        await session.close()
                    except Exception as exc:  # noqa: BLE001 - preserve the primary error
                        logger.warning("E2EE session rollback close failed: %s", exc)
                        if connection is not None:
                            try:
                                await connection.close()
                            except Exception:  # noqa: BLE001
                                pass
                else:
                    if connection is not None:
                        try:
                            await connection.close()
                        except Exception:  # noqa: BLE001
                            pass
                    if owns_store and opened_store is not None:
                        try:
                            await opened_store.close()
                        except Exception:  # noqa: BLE001
                            pass
            finally:
                # Normally session.close() or the block above already released
                # the slot.  This is the last-resort release so a broken close
                # path cannot wedge the account forever.
                async with _ACTIVE_LOCK:
                    current = _ACTIVE_USERS.get(user_id)
                    if current is _RESERVED or current is session:
                        _ACTIVE_USERS.pop(user_id, None)
            raise

    @staticmethod
    async def _default_connection_factory(
        *,
        state,
        store: KeyStore,
        cat,
        endpoint: str,
        origin: str,
    ) -> E2EEConnection:
        async def factory(_endpoint, *, headers, compression, http_client=None, proxy=None):
            if _endpoint != endpoint or http_client is not state._session:
                raise RuntimeError("unexpected websocket endpoint")
            return _SocketAdapter(
                await state._session.ws_connect(
                    _endpoint, headers=headers, compress=15, autoping=True
                )
            )

        return await E2EEConnection.connect(
            keystore=store,
            facebook_user_id=state.user_id,
            cat=cat,
            browser_user_agent=state._userAgent,
            websocket_factory=factory,
            config=MessengerWebSocketConfig(
                endpoint=endpoint,
                base_url=origin,
                user_agent=state._userAgent,
                timeout=30.0,
                receive_timeout=None,
                http_client=state._session,
            ),
        )

    @staticmethod
    async def _register_device(
        state,
        store: KeyStore,
        cat_result,
        registrar_factory: Callable[..., LiveDeviceRegistrar] | None,
    ) -> None:
        timestamp = int(time.time())
        generated = generate_device(
            timestamp=timestamp,
            uuid_factory=uuid.uuid4,
            # Bind the durable device to the account that registered it, so a
            # store accidentally reused for another login is detectable before
            # a connection is opened.
            metadata={"fbid": str(state.user_id)},
        )
        await store.save_device(generated.record)

        if registrar_factory is not None:
            registrar = registrar_factory(
                fbid=int(state.user_id),
                app_id=int(state._userAppID),
                device_uuid=generated.device_uuid,
                cat=cat_result.cat,
                timestamp=timestamp,
            )
        else:
            registrar = LiveDeviceRegistrar(
                _registration_dispatch(state),
                fbid=int(state.user_id),
                app_id=int(state._userAppID),
                device_uuid=generated.device_uuid,
                cat=cat_result.cat,
                timestamp=timestamp,
                headers=build_registration_headers(),
            )

        prepared = await registrar.prepare(generated.record)
        outcome = await registrar.register(prepared, store)
        if outcome.state is not RegistrationState.LOCALLY_PERSISTED:
            raise E2EERegistrationError(
                f"device registration did not complete: {outcome.state.value}",
                state=outcome.state,
            )

    # -- public surface --------------------------------------------------

    @property
    def connection(self) -> E2EEConnection:
        return self._connection

    @property
    def store(self) -> KeyStore:
        return self._store

    @property
    def orchestrator(self) -> E2EESendOrchestrator:
        return self._orchestrator

    @property
    def lifecycle_report(self) -> LifecycleReport | None:
        return self._connection.lifecycle_report

    @property
    def user_id(self) -> str:
        return self._user_id

    @property
    def failure(self) -> BaseException | None:
        """The failure that ended the session, or ``None``.

        A clean caller-initiated :meth:`close` leaves this ``None``; a terminal
        event-stream/transport failure records the underlying runtime error.
        """
        if self._failure is not None:
            return self._failure
        return getattr(self._connection, "failure", None)

    @property
    def failure_event(self) -> asyncio.Event:
        """Set once a failure has been recorded (never set on a clean close)."""
        return self._failure_event

    @property
    def closed(self) -> bool:
        """True once teardown has completed."""
        return self._closed_event.is_set()

    @property
    def media_service(self) -> "MediaService":
        """The lazily-created media service for this connection."""
        return self._get_media_service()

    async def wait_closed(self) -> BaseException | None:
        """Wait for complete teardown; return the failure, or ``None``.

        This is the supported wait seam for an owner that wants to observe a
        session after handing it control::

            failure = await session.wait_closed()

        A terminal event-stream close (the coordinator's
        :class:`~fbchat_muqit.e2ee.coordinator.EventStreamClosedError`) is
        recorded as the session failure and triggers teardown, so the waiter
        returns instead of hanging on a dead stream.  A caller-initiated
        ``close()`` returns ``None``.
        """
        if not self._closed_event.is_set():
            failure_event = getattr(self._connection, "failure_event", None)
            if isinstance(failure_event, asyncio.Event):
                closed_waiter = asyncio.create_task(self._closed_event.wait())
                failure_waiter = asyncio.create_task(failure_event.wait())
                try:
                    await asyncio.wait(
                        {closed_waiter, failure_waiter},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    pending = [
                        task for task in (closed_waiter, failure_waiter)
                        if not task.done()
                    ]
                    for task in pending:
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                if not self._closed_event.is_set():
                    failure = self.failure
                    if failure is None:
                        failure = EventStreamClosedError(
                            "E2EE event stream closed"
                        )
                    self._record_failure(failure)
                    self._start_close()
                    await self._closed_event.wait()
            else:
                await self._closed_event.wait()
        return self._failure

    # -- message actions -------------------------------------------------

    async def send_text(
        self,
        peer_id: str | int,
        text: str,
        *,
        reply_to=None,
        reply_to_sender: str | int | None = None,
        forwarded: bool = False,
        mentions: Iterable[tuple[str, int, int]] | None = None,
    ):
        """Send an E2EE text message, optionally as a reply or a forward.

        ``reply_to`` names the quoted message and may be:

        * a canonical :class:`~fbchat_muqit.models.Message` received from this
          peer — its id and sender become the quote, which is the common case;
        * a ``QuotedReference`` when the caller already has one;
        * a message-id string, in which case ``reply_to_sender`` supplies the
          quoted author's user id (Messenger expects the author on the quote).

        ``forwarded=True`` marks the message as forwarded
        (``Metadata.isForwarded`` with a score of 1), which is how a forward is
        distinguishable from a fresh message carrying the same text.

        ``mentions`` is an iterable of ``(user_id, offset, length)`` triples;
        offsets and lengths are character positions inside ``text``.
        """
        from .application.text_messages import build_text_message
        from .send import QuotedReference

        quoted = _quoted_reference(reply_to, reply_to_sender)
        consumer = build_text_message(text, mentions=mentions)
        return await self._orchestrator.send(
            JID(str(peer_id), "msgr"),
            consumer.SerializeToString(deterministic=True),
            own_jid=self._own_jid(),
            quoted=quoted,
            is_forwarded=forwarded,
            forwarding_score=1 if forwarded else None,
        )

    async def send_link_share(
        self,
        peer_id: str | int,
        url: str,
        *,
        title: str | None = None,
        description: str | None = None,
        identifier: str | None = None,
        is_facebook: bool = False,
        reply_to=None,
        reply_to_sender: str | int | None = None,
    ):
        """Send a URL preview as an Armadillo XMA share."""
        from .application.xma_shares import build_link_share

        quoted = _quoted_reference(reply_to, reply_to_sender)
        payload = build_link_share(
            url,
            title=title,
            description=description,
            identifier=identifier,
            is_facebook=is_facebook,
        )
        return await self._orchestrator.send(
            JID(str(peer_id), "msgr"),
            payload,
            own_jid=self._own_jid(),
            quoted=quoted,
            sub_protocol="armadillo",
            sub_protocol_version=1,
        )

    async def send_media_group(
        self,
        peer_id: str | int,
        items,
        *,
        caption: str | None = None,
        mentions=None,
        reply_to=None,
        reply_to_sender=None,
    ):
        """Send one grouped E2EE media action.

        ``items`` is a sequence of ``(media_type, source, options)`` triples
        where ``media_type`` is an :class:`AttachmentType`.  A supplied caption
        is sent as the paired first text message; multiple media messages share
        the same media group id and sequential group indices.  Legacy kind
        strings are accepted for compatibility.
        """
        from . import attachments

        recipient = JID(str(peer_id), "msgr")
        service = self._get_media_service()
        quoted = _quoted_reference(reply_to, reply_to_sender)
        return await attachments.send_media_group(
            self._orchestrator,
            service,
            recipient,
            items,
            caption=caption,
            mentions=mentions,
            quoted=quoted,
            own_jid=self._own_jid(),
        )

    async def send_media(
        self,
        media_type: AttachmentType,
        peer_id: str | int,
        source,
        **options,
    ):
        """Upload and send one media message.

        ``media_type`` is an :class:`~fbchat_muqit.models.attachment.AttachmentType`:

        * ``IMAGE``, ``STICKER``, ``VIDEO``, ``GIF``, ``AUDIO`` and ``FILE``
          upload and send the corresponding media message;
        * ``CONTACT`` takes an inline vCard string as ``source``;
          ``LOCATION`` takes a ``(latitude, longitude)`` pair;
        * ``CONTACT_SHARE`` takes an optional preview image source (plus
          ``profile_id`` and ``display_name`` options) and sends Messenger's
          Armadillo contact card;
        * ``LOCATION_SHARE`` takes coordinates and sends the Armadillo pinned
          location card.

        Every helper's keyword options pass through unchanged (for example
        ``caption``, ``mimetype``, ``width``, ``seconds``, ``file_name``,
        ``ptt``).  Legacy kind strings are accepted for compatibility.

        The sender's own JID is added by default so the account's other devices
        receive a copy; pass ``own_jid=...`` explicitly to override it.
        """
        from . import attachments

        attachment_type = attachments.coerce_attachment_type(media_type)
        if isinstance(media_type, str) and media_type.strip().lower().replace("-", "_") in (
            "voice",
            "ptt",
        ):
            options.setdefault("ptt", True)
        recipient = JID(str(peer_id), "msgr")
        service = self._get_media_service()
        options.setdefault("own_jid", self._own_jid())

        if attachment_type is AttachmentType.IMAGE:
            return await attachments.send_image(
                self._orchestrator, service, recipient, source, **options
            )
        if attachment_type is AttachmentType.STICKER:
            return await attachments.send_sticker(
                self._orchestrator, service, recipient, source, **options
            )
        if attachment_type is AttachmentType.VIDEO:
            return await attachments.send_video(
                self._orchestrator, service, recipient, source, **options
            )
        if attachment_type is AttachmentType.GIF:
            return await attachments.send_gif(
                self._orchestrator, service, recipient, source, **options
            )
        if attachment_type is AttachmentType.AUDIO:
            return await attachments.send_audio(
                self._orchestrator, service, recipient, source, **options
            )
        if attachment_type is AttachmentType.FILE:
            return await attachments.send_document(
                self._orchestrator, service, recipient, source, **options
            )
        if attachment_type is AttachmentType.CONTACT:
            return await attachments.send_contact(
                self._orchestrator, service, recipient, source, **options
            )
        if attachment_type is AttachmentType.LOCATION:
            if isinstance(source, (tuple, list)) and len(source) == 2:
                latitude, longitude = source
            else:
                latitude = options.pop("latitude")
                longitude = options.pop("longitude")
            return await attachments.send_location(
                self._orchestrator, service, recipient, latitude, longitude,
                **options,
            )
        if attachment_type is AttachmentType.CONTACT_SHARE:
            profile_id = options.pop("profile_id")
            display_name = options.pop("display_name")
            if source is not None:
                options.setdefault("preview", source)
            return await attachments.send_contact_share(
                self._orchestrator, recipient, profile_id, display_name,
                service=service, **options,
            )
        if attachment_type is AttachmentType.LOCATION_SHARE:
            if isinstance(source, (tuple, list)) and len(source) == 2:
                latitude, longitude = source
            else:
                latitude = options.pop("latitude")
                longitude = options.pop("longitude")
            return await attachments.send_location_share(
                self._orchestrator, recipient, latitude, longitude,
                service=service, **options,
            )
        raise ValueError(
            f"unsupported media_type {attachment_type!r}; expected an outbound AttachmentType"
        )

    async def download_media(self, message, *, media_type: MediaType | None = None) -> bytes:
        """Download and verify the blob a received media message describes.

        ``message`` may be a canonical :class:`~fbchat_muqit.models.Message`
        whose attachment carries an encrypted :class:`MediaDescriptor`, a
        ``ReceivedMessage`` wrapping one, or a bare descriptor.  Nothing is
        downloaded automatically when a message arrives; this is the explicit call.
        """
        from .attachments import download_media as _download

        descriptor, inferred = _message_media(message)
        return await _download(
            self._get_media_service(),
            descriptor,
            media_type=media_type or inferred,
        )

    async def react(
        self, peer_id: str | int, message_id: str, emoji: str, *, from_me: bool = False
    ):
        """React to an E2EE message.  ``from_me`` must match the target's sender."""
        return await send_reaction(
            self._orchestrator, JID(str(peer_id), "msgr"), message_id, emoji,
            from_me=from_me, own_jid=self._own_jid(),
        )

    async def unreact(
        self, peer_id: str | int, message_id: str, *, from_me: bool = False
    ):
        """Remove our reaction from an E2EE message."""
        return await send_reaction_removal(
            self._orchestrator, JID(str(peer_id), "msgr"), message_id,
            from_me=from_me, own_jid=self._own_jid(),
        )

    async def edit_message(self, peer_id: str | int, message_id: str, new_text: str):
        """Replace the text of a message we sent."""
        return await send_edit(
            self._orchestrator, JID(str(peer_id), "msgr"), message_id, new_text,
            own_jid=self._own_jid(),
        )

    async def unsend(self, peer_id: str | int, message_id: str):
        """Unsend a message we sent, for everyone."""
        return await send_revoke(
            self._orchestrator, JID(str(peer_id), "msgr"), message_id,
            own_jid=self._own_jid(),
        )

    async def mark_read(
        self, peer_id: str | int, message_ids: str | tuple[str, ...] | list[str],
        *, read_self: bool = False,
    ) -> None:
        """Send an E2EE read receipt so the peer sees "seen".

        ``message_ids`` is one id or a sequence; the peer's client marks those
        messages read.  A one-way stanza, not an application message.
        """
        ids = (message_ids,) if isinstance(message_ids, str) else tuple(message_ids)
        await _mark_read(
            self._connection.send, JID(str(peer_id), "msgr"), ids,
            read_self=read_self,
        )

    async def send_chatstate(
        self, peer_id: str | int, state: ChatState | str
    ) -> None:
        """Send one typing/recording/idle chat-state stanza to ``peer_id``.

        ``state`` is a :class:`~fbchat_muqit.models.enums.ChatState`.  Legacy
        string values are coerced for compatibility.  Availability is
        announced first when the session has not done so yet: live testing
        showed the server drops chatstate from a connection that never sent
        ``<presence type="available">``, so a typing indicator would silently
        never arrive.  The stanza itself is one-way (``NO_ACK``).
        """
        from .chatstate import build_chatstate

        await self._connection.ensure_presence()
        node = build_chatstate(JID(str(peer_id), "msgr"), state)
        await self._connection.send(node)

    def _own_jid(self) -> JID:
        return JID(self._user_id, "msgr", self._device_id)

    async def get_devices(self, user_id: str | int | None = None) -> tuple[DeviceInfo, ...]:
        """Return the cached device list for ``user_id`` (default: self)."""
        return await self._store.get_devices(str(user_id or self._user_id))

    async def close(self) -> None:
        """Stop the receive loop, release media, close the connection and store.

        Idempotent: every caller awaits the same teardown task.  The account's
        exclusive slot is released only at the end of that task, so a session
        that is still tearing down still blocks a second connection.
        """
        task = self._start_close()
        await asyncio.shield(task)

    def _start_close(self) -> asyncio.Task[None]:
        """Create the one teardown task, or return the existing one."""
        task = self._close_task
        if task is None:
            task = asyncio.create_task(self._close_impl(), name="e2ee-session-close")
            self._close_task = task
            task.add_done_callback(_retrieve_exception)
        return task

    async def __aenter__(self) -> "E2EESession":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    # -- internals -------------------------------------------------------

    def _record_failure(self, failure: BaseException | None) -> None:
        if failure is None or self._failure is not None:
            return
        self._failure = failure
        self._failure_event.set()

    def _get_media_service(self) -> "MediaService":
        """Return the media service, constructing it on first use."""
        if self._media_service is None:
            if self._media_factory is not None:
                service = self._media_factory()
            else:
                from .media.service import MediaService

                service = MediaService(self._connection.request)
            self._media_service = service
        return self._media_service

    async def _receive_loop(self) -> None:
        assert self._receiver is not None
        terminal: BaseException | None = None
        try:
            while not self._closed:
                try:
                    event = await self._receiver.receive()
                except ReceiveClosedError:
                    break
                except EventStreamClosedError as exc:
                    # The coordinator closed the event stream because the
                    # transport/lifecycle reader died.  This is terminal: the
                    # old loop logged and retried forever over a dead stream.
                    terminal = self.failure or exc
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - one bad stanza must not stop the loop
                    logger.warning("E2EE receive error: %s", exc)
                    await asyncio.sleep(0.05)
                    continue

                if isinstance(event, InboundReceipt) and event.retry is not None:
                    await self._handle_retry(event.retry)

                if isinstance(event, InboundNotification) and self._lifecycle is not None:
                    try:
                        await self._lifecycle.on_notification(event)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("E2EE lifecycle notification failed: %s", exc)

                if self._event_sink is None:
                    continue
                try:
                    await dispatch_inbound(self._event_sink, event)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("E2EE event dispatch failed: %s", exc)
        except asyncio.CancelledError:
            raise
        finally:
            if terminal is not None:
                self._record_failure(terminal)
                # Do not await teardown from the receive task: teardown cancels
                # this very task.  The close task owns the slot release and sets
                # the closed event that wait_closed() observes.
                self._start_close()

    async def _handle_retry(self, receipt: RetryReceipt) -> None:
        """Resend one message to a peer device that could not decrypt it.

        The peer answers a failed decrypt with ``<receipt type="retry">``; the
        reference re-encrypts the named message for that device and resends it.
        The retry count caps the exchange so two clients cannot ping-pong.
        """
        if receipt.sender is None:
            return
        if receipt.retry_count >= MAX_RETRY_COUNT:
            logger.warning(
                "E2EE retry for %s from %s exceeded the cap (%d); not resending",
                receipt.message_id, receipt.sender, receipt.retry_count,
            )
            return
        try:
            resent = await self._orchestrator.resend_to_device(
                receipt.message_id, receipt.sender, bundle=receipt.bundle
            )
        except Exception as exc:  # noqa: BLE001 - a failed retry must not stop receive
            logger.warning(
                "E2EE retry resend for %s to %s failed: %s",
                receipt.message_id, receipt.sender, exc,
            )
            return
        if resent:
            logger.info(
                "E2EE resent %s to %s on retry receipt #%d",
                receipt.message_id, receipt.sender, receipt.retry_count,
            )

    def _on_device_list_changed(self, owner: JID) -> None:
        try:
            self._orchestrator.invalidate_devices(owner)
        except Exception:  # noqa: BLE001
            pass

    async def _close_impl(self) -> None:
        self._closed = True
        try:
            task, self._receive_task = self._receive_task, None
            if (
                task is not None
                and task is not asyncio.current_task()
                and not task.done()
            ):
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

            service, self._media_service = self._media_service, None
            if service is not None:
                close = getattr(service, "close", None)
                if close is not None:
                    try:
                        await close()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("E2EE media service close failed: %s", exc)

            close = getattr(self._connection, "close", None)
            if close is not None:
                try:
                    await close()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("E2EE connection close failed: %s", exc)

            if self._owns_store:
                close = getattr(self._store, "close", None)
                if close is not None:
                    try:
                        await close()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("E2EE store close failed: %s", exc)
        finally:
            # A client tracking callback is best-effort: its failure must not
            # leave the reservation held or the closed event unset.
            self._forget_client()
            async with _ACTIVE_LOCK:
                if _ACTIVE_USERS.get(self._user_id) is self:
                    _ACTIVE_USERS.pop(self._user_id, None)
            self._closed_event.set()

    def _forget_client(self) -> None:
        callback = getattr(self._client, "_forget_e2ee_session", None)
        if callback is None:
            return
        try:
            result = callback(self)
            if inspect.isawaitable(result):
                asyncio.create_task(
                    _consume_hook(result, "_forget_e2ee_session")
                )
        except Exception as exc:  # noqa: BLE001 - teardown must finish
            logger.warning("E2EE client forget callback failed: %s", exc)


def _client_event_sink(client) -> EventSink | None:
    """Resolve the client's own event publisher when no sink was supplied.

    The internal E2EE publisher is preferred (an owner may implement one to keep
    E2EE events off the MQTT queue); a client that inherits the normal event
    dispatcher still works through its ``dispatch`` method, which is what the
    legacy fake clients in the test suite expose.
    """
    for name in ("_publish_e2ee_event", "_publish_event", "dispatch"):
        candidate = getattr(client, name, None)
        if callable(candidate):
            return candidate
    return None


def _call_client_hook(client, name: str, session: "E2EESession") -> None:
    """Call an optional non-awaiting client tracking hook.

    A synchronous exception propagates (so ``connect`` can roll back).  An
    async hook is scheduled and its failure logged; the hook contract is
    deliberately non-awaiting, so it must not gate the connect result.
    """
    callback = getattr(client, name, None)
    if callback is None:
        return
    result = callback(session)
    if inspect.isawaitable(result):
        asyncio.create_task(_consume_hook(result, name))


async def _consume_hook(awaitable: Awaitable[Any], name: str) -> None:
    try:
        await awaitable
    except Exception as exc:  # noqa: BLE001 - a tracking hook is best-effort
        logger.warning("E2EE client %s callback failed: %s", name, exc)


def _verify_device_account(device, user_id: str) -> None:
    """Refuse a stored device explicitly bound to a different account.

    ``DeviceRecord.metadata`` is opaque to the KeyStore.  When a key is present
    (new registrations write ``fbid``), a mismatch is a hard error: connecting
    would advertise another account's Signal identity.  An unbound legacy device
    is accepted; re-enrolment is not attempted here.
    """
    metadata = getattr(device, "metadata", None)
    if not isinstance(metadata, dict):
        return
    for key in _ACCOUNT_METADATA_KEYS:
        value = metadata.get(key)
        if value is None:
            continue
        bound = str(value)
        if bound and bound != user_id:
            raise E2EEError(
                f"stored E2EE device is bound to account {bound}, not {user_id}; "
                "refusing to connect"
            )


def _media_type_for_mimetype(mimetype: str) -> MediaType:
    value = (mimetype or "").lower()
    if value.startswith("image/"):
        return MediaType.IMAGE
    if value.startswith("video/"):
        return MediaType.VIDEO
    if value.startswith("audio/"):
        return MediaType.AUDIO
    return MediaType.DOCUMENT


def _message_media(message) -> tuple[object, MediaType]:
    """Return ``(MediaDescriptor, MediaType)`` for a received media message."""
    from ..models.attachment import (
        AudioAttachment,
        GifAttachment,
        ImageAttachment,
        StickerAttachment,
        VideoAttachment,
    )
    from ..models.media import MediaDescriptor
    from ..models.message import Message

    model = getattr(message, "model", message)
    if isinstance(model, MediaDescriptor):
        return model, _media_type_for_mimetype(model.mimetype)

    descriptor = None
    media_type = None
    if isinstance(model, Message):
        for attachment in model.attachments:
            candidate = getattr(attachment, "media", None)
            if not isinstance(candidate, MediaDescriptor):
                continue
            descriptor = candidate
            if isinstance(attachment, (ImageAttachment, StickerAttachment)):
                media_type = MediaType.IMAGE
            elif isinstance(attachment, (VideoAttachment, GifAttachment)):
                media_type = MediaType.VIDEO
            elif isinstance(attachment, AudioAttachment):
                media_type = MediaType.AUDIO
            else:
                media_type = _media_type_for_mimetype(candidate.mimetype)
            break
    if not isinstance(descriptor, MediaDescriptor):
        raise ValueError("message does not carry downloadable media")
    return descriptor, media_type or _media_type_for_mimetype(descriptor.mimetype)


def _participant_jid(sender: str | int) -> str:
    """Normalise a sender to the ``user@msgr`` form a quote carries."""
    value = str(sender)
    return value if "@" in value else f"{value}@msgr"


def _quoted_reference(reply_to, reply_to_sender) -> "object | None":
    """Turn the ``reply_to`` argument into a ``QuotedReference``, or ``None``."""
    from ..models.message import Message
    from .send import QuotedReference

    if reply_to is None:
        return None
    if isinstance(reply_to, QuotedReference):
        return reply_to
    if isinstance(reply_to, Message) and reply_to.is_e2ee:
        return QuotedReference(
            reply_to.id, participant=_participant_jid(reply_to.sender_id)
        )
    if isinstance(reply_to, str) and reply_to:
        if reply_to_sender is None:
            raise ValueError(
                "reply_to_sender is required when reply_to is a message id"
            )
        return QuotedReference(
            reply_to, participant=_participant_jid(reply_to_sender)
        )
    raise TypeError(
        "reply_to must be a received E2EE Message, a QuotedReference, "
        "a message-id str, or None"
    )


def _retrieve_exception(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


class _LazySession:
    """Awaitable / async-context wrapper that connects on first use."""

    def __init__(self, client: "Client", kwargs: dict[str, Any]) -> None:
        self._client = client
        self._kwargs = kwargs
        self._session: E2EESession | None = None

    async def _get(self) -> E2EESession:
        if self._session is None:
            self._session = await E2EESession.connect(self._client, **self._kwargs)
        return self._session

    def __await__(self):
        return self._get().__await__()

    async def __aenter__(self) -> E2EESession:
        return await self._get()

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._session is not None:
            await self._session.close()


__all__ = [
    "DEFAULT_ENDPOINT",
    "DEFAULT_ORIGIN",
    "E2EEAlreadyRunningError",
    "E2EEError",
    "E2EERegistrationError",
    "E2EESession",
    "E2EESessionConfig",
    "default_store_path",
]
