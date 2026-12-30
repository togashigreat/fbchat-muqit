Transports and capabilities
===========================

fbchat-muqit presents one :class:`~fbchat_muqit.Client` for one Facebook
account. The client owns the authenticated HTTP session and coordinates its
services internally; callers do not create or sequence them. Its public surface
is composed:

- ``client.messenger`` — ordinary and encrypted Messenger operations
  (``send_message``, ``send_media``, ``react``, ``typing``, history/settings,
  etc.).
- ``client.facebook`` — Facebook posts, uploads and friend management
  (``publish_post``, ``upload_photo``, etc.).
- ``client.events`` — event decorators and listeners (``event``,
  ``message_handler``, ``add_listener``).

The root client keeps authentication, lifecycle (``start``/``connect``/``close``),
``uid``/``name`` and presence helpers.

What the client owns
--------------------

- **Ordinary Messenger transport** — MQTT for live messages and ordinary
  actions, GraphQL for threads and history, and Lightspeed for ordinary thread
  settings.
- **Contact presence** — a separate gateway connection that carries the
  contact-presence snapshot and the account's availability updates.
- **Encrypted session** — the Noise connection, the per-account device store,
  Signal state, the receive loop, encrypted media and encrypted thread
  operations. It is opened for an account that already has a device store, or
  when you explicitly enable it.
- **Encrypted metadata mailbox** — an optional live feed for encrypted admin
  changes (``mailbox_events=True`` on ``Client``). It is not a settings cache
  and is not started by default.

These pipelines stay independent. They are coordinated for lifecycle and event
delivery, not merged into one connection.

Lifecycle
---------

``start()`` and ``async with Client(...)`` authenticate over HTTP only.
``connect()`` (also ``start_listening()``) starts the live services enabled for
the client and returns once they are up. ``listen()`` connects and then waits
until the client is stopped or a required service cannot recover. ``run()`` is
the blocking wrapper for synchronous programs.

``stop_listening()`` stops live services but keeps the authenticated HTTP
session usable. ``close()`` releases everything, and is idempotent. Handlers
should finish cooperatively; a synchronous handler that is already running
cannot be forcibly cancelled.

Reconnecting and missed messages
--------------------------------

A dropped socket is recovered in place: the MQTT transport keeps its sync
cursor and reconnects with bounded backoff, and the encrypted session is
reopened with the same registered device.

A deliberate ``stop_listening()`` followed by ``connect()`` is different. The
client carries the last sync cursor into the new connection and asks for diffs,
but live testing showed Messenger did not replay the messages that arrived
while the listener was stopped — for either transport. Treat the live stream as
a live stream, not a mailbox: after a restart, use ``fetch_thread_messages`` if
you need what was missed. Pending-message catch-up is not implemented.

Sending
-------

``client.messenger.send_message`` classifies the thread from the server before
it does anything else. A positively encrypted thread goes through the encrypted
session; every other known thread uses the ordinary path. If the thread cannot
be classified, the call raises instead of guessing a transport. A thread that
has been observed as encrypted is never sent as plaintext.

To see that decision yourself, use
``client.messenger.resolve_thread(thread_id)`` (its ``is_e2ee`` property is the
answer) or ``client.messenger.is_encrypted(thread_id)``. Both accept
``refresh=True`` to bypass the short-lived ordinary classification cache;
an encrypted classification is never downgraded.

The return value of ``send_message`` is the message id accepted by the server.
Two failure outcomes are distinct:

- :class:`~fbchat_muqit.MessageNotSentError` — nothing was submitted (for
  example the target could not be resolved, no recipient devices were
  available, or the request was rejected before submission).
- :class:`~fbchat_muqit.MessageDeliveryUnknownError` — the message was
  submitted but no positive acknowledgement arrived. Its ``message_id`` is set
  when known. The library does not replay ambiguous writes automatically.

Replies accept a received message object or a message id. Encrypted replies
that name only an id also need ``reply_to_sender``; passing the received
``Message`` object supplies the author automatically. Mentions are sent as
``Mention`` objects and apply to the message text/caption.

``client.messenger.forward_message`` accepts a received message or a message
id. Ordinary threads ask the server to re-send the source by id; encrypted
threads have no forward-by-id operation, so the source text is re-sent with the
forwarded marker (pass ``text=`` if the model has no body).

By default ``client.messenger.send_message`` sends text unchanged. Passing
``is_url=True`` with an http(s) URL asks an encrypted thread to send an
Armadillo link-preview card: the client makes one authenticated GET for the
title, description and Facebook post identifier, then sends the minimal
receiver-fetch XMA (or an external-link XMA for non-Facebook URLs). If that
single request fails, the message falls back to normal encrypted text. Ordinary
threads ignore ``is_url`` and send normally.

For a link card with explicit metadata, call
``client.messenger.send_link_share(url, thread_id, title=...,
description=..., identifier=..., is_facebook=...)``. Encrypted threads send
the Armadillo XMA with those values; ordinary threads send the URL as text and
let Messenger generate its own preview.

On an encrypted thread, ``client.messenger.send_message`` accepts local media
sources in ``file_path`` and public http(s) sources in ``file_url`` (images,
GIFs, videos, audio and documents, inferred from content). Multiple files are
sent as one grouped action with shared media-group metadata; a text caption is
sent as the paired caption message (with mentions when supplied), and
``reply_to_message`` applies to the paired media action. ``sticker`` accepts a
local path, bytes, file-like object or URL for encrypted threads; a server
sticker id and server-side ``files_ids`` cannot be encrypted without the
underlying bytes.

``client.messenger.send_media_group(thread_id, items, caption=..., mentions=...,
reply_to_message=...)`` is the lower-level grouped form for per-item options
(``items`` are ``(media_type, source, options)`` entries where ``media_type``
is an :class:`~fbchat_muqit.AttachmentType`); it is encrypted-only. Ordinary
threads use ``send_message`` with multiple files instead.

Media
-----

``client.messenger.send_media`` and its helpers (``send_image``,
``send_video``, ``send_gif``, ``send_audio``, ``send_document``,
``send_sticker``) take an :class:`~fbchat_muqit.AttachmentType` such as
``AttachmentType.IMAGE``, ``AttachmentType.VIDEO``, ``AttachmentType.GIF``,
``AttachmentType.AUDIO``, ``AttachmentType.FILE``, ``AttachmentType.STICKER``,
``AttachmentType.CONTACT_SHARE`` or ``AttachmentType.LOCATION_SHARE``.
Ordinary threads accept a local file path or an http(s) URL. Encrypted threads
also accept raw bytes and file-like objects, encrypting and uploading them.
Contact (inline vCard), location (inline coordinates), contact-share and
location-share kinds are encrypted-only; other kinds raise
``MessageSendError`` on ordinary threads.

For Messenger contact cards use
``client.messenger.send_contact(text, contact_id, thread_id, display_name=...,
preview=None)``. On an encrypted thread it sends the Armadillo XMA contact card
and optionally uploads ``preview`` (bytes or a local image path); on an
ordinary thread it publishes the ``/ls_req`` contact-sharing task and returns
``None``.

Inbound media is never downloaded automatically. Call
``client.messenger.download_media(message)`` explicitly; it returns bytes, or
writes to ``destination`` when one is given. Both transports deliver canonical
``Message`` objects with typed attachments (``ImageAttachment``,
``VideoAttachment``, ``AudioAttachment``, ``FileAttachment``,
``StickerAttachment``, ``LocationAttachment``, ``ContactAttachment``, …).
Ordinary attachments carry remote URLs; encrypted attachments carry a
``media`` :class:`~fbchat_muqit.MediaDescriptor` and an
``encrypted_thumbnail`` descriptor instead of a directly viewable URL.

Every image send carries its pixel dimensions, MIME type, byte length, media
key timestamp and a dimensions-only thumbnail; those are what Messenger needs
to render it. Use a real picture: a 1×1 or fully transparent image is delivered
intact but shows as a blank bubble, which is the source's fault rather than a
missing field.

On encrypted threads, an image/video ``caption`` is sent as one paired action:
the caption text message followed by the media message, linked with Meta's
``media_caption_association`` and media-group metadata so clients render them
as one media+caption message. Messenger web ignores the media message's
embedded caption field, so the caption cannot live there alone.

Models
------

Ordinary and encrypted messages use the same public ``Message`` model. The
encrypted-specific fields live in ``message.e2ee_metadata`` and encrypted media
descriptors live on the attachment's ``media`` field. See
:doc:`model-migration` for the complete mapping from former separate E2EE
models.

Actions
-------

``client.messenger.react``, ``unreact``, ``unsend`` and ``edit_message`` return
an :class:`~fbchat_muqit.ActionResult`:

- ``accepted`` — the server acknowledged the change.
- ``rejected`` — the server refused it; ``error`` says why.
- ``unknown`` — the request went out but no usable reply came back.

Acceptance is a server acknowledgement, not proof that every participant's
client has rendered the change. ``typing`` and ``mark_read`` are one-way
stanzas (or a thread watermark) and return ``None``.

Encrypted reactions need ``from_me=True`` or ``False`` so the target's author
is known. Pass ``reaction=""`` to ``client.messenger.react`` to remove a
reaction on either transport (encrypted threads still need ``from_me``), or call
``client.messenger.unreact(message_id, thread_id, from_me=...)`` directly.
Encrypted read receipts name message ids: use
``client.messenger.mark_read(thread_id, message_ids)``.
``client.messenger.mark_as_read(thread_id)`` is the ordinary thread watermark
and raises on an encrypted thread. ``mark_as_unread(thread_id)`` is the
ordinary thread counterpart. Editing is implemented for encrypted threads only.

Typing works on both transports. On an encrypted thread the client announces
availability first, because Messenger only delivers chatstate from a connection
that has done so. ``client.messenger.typing(thread_id, state)`` takes a
:class:`~fbchat_muqit.ChatState` enum: ``ChatState.TYPING``, ``ChatState.IDLE``
or (encrypted-only) ``ChatState.RECORDING_AUDIO``. The legacy boolean form
(``client.messenger.typing(thread_id, True/False)``) remains supported.
Incoming typing arrives on both transports as ``EventType.TYPING`` with the
canonical :class:`~fbchat_muqit.Typing` model whose ``state`` is a
``TypingState`` and whose ``is_e2ee`` distinguishes the transport.

Reactions, unsends, edits, receipts and typing all normalize to canonical event
models on both transports. Check ``event.is_e2ee`` when you need the source
transport; only decrypt failures and other E2EE-only outcomes use
``EventType.E2EE_EVENT``.

Thread settings, pins and history
---------------------------------

History, pins and settings use the same methods for both transports where
supported:

- ``fetch_thread_messages`` works for both and returns server-visible messages
  (including admin entries as ``MessageType.ADMIN_TEXT``). It is not a
  decrypted archive: content the server does not return in the clear remains
  unavailable here.
- ``get_pinned_messages(thread_id)`` returns pinned messages for either
  transport (E2EE pins come from a Lightspeed snapshot).
- ``get_thread_state(thread_id)`` returns mute/read-receipt/sharing state
  (E2EE values come from Lightspeed; ordinary values from GraphQL).
- ``change_thread_theme``, ``change_thread_emoji`` and ``change_nickname``
  work on ordinary and E2EE threads; E2EE updates go through the DGW
  ``lightspeed`` stream with the E2EE metadata sync group.
- ``get_thread_settings(thread_id)`` is ordinary-only. Encrypted
  nickname/theme/quick-reaction readback is unavailable and raises
  :class:`~fbchat_muqit.exception.errors.E2EEThreadSettingsUnavailable`
  rather than returning a partial cache.
  Changes still arrive as live events
  (``THREAD_NICKNAME_CHANGE`` / ``THREAD_THEME_CHANGE`` /
  ``THREAD_EMOJI_CHANGE``) while the mailbox is subscribed, and past admin
  entries appear in ``fetch_thread_messages``.

Presence
--------

Import ``Availability`` from ``fbchat_muqit.dgw``:

.. code-block:: python

   from fbchat_muqit.dgw import Availability

   await client.set_availability(Availability.ACTIVE)  # or IDLE / OFFLINE

This updates the account's advertised availability through the presence
connection. ``client.get_presence(user_id)``, ``client.get_presence_map()`` and
``client.get_contact_presence(...)`` read the last observed snapshot; they
never issue a request. Live updates arrive as
``EventType.CONTACT_PRESENCE`` with a ``{user_id: PresenceUpdate}`` mapping.
The legacy ``EventType.PRESENCE`` carries the older ``Presence`` model.

Capability summary
------------------

.. list-table::
   :header-rows: 1

   * - Feature
     - Ordinary thread
     - Encrypted one-to-one thread
   * - Text send / receive
     - Yes
     - Yes
   * - Replies
     - Yes
     - Yes (author required when replying by id)
   * - Forwarding
     - Server-side by message id
     - Text re-send with forwarded marker
   * - Images, video, audio, documents, stickers
     - Local path or URL
     - Local path, URL, bytes or file-like
   * - Contact cards
     - Yes
     - Yes (Armadillo XMA)
   * - Reactions / unsend
     - Yes
     - Yes (reaction needs the author)
   * - Typing
     - Yes
     - Yes (send and receive)
   * - Read receipts
     - Thread watermark
     - Named message ids
   * - Edit
     - Not implemented
     - Yes
   * - Encrypted group messaging
     - n/a
     - Not implemented
   * - Decrypted history
     - n/a
     - Not implemented; history is server-visible only

Encrypted device store
----------------------

Encrypted messaging uses a per-account SQLite store under
``$XDG_DATA_HOME/fbchat-muqit/e2ee/<uid>.sqlite`` (or
``~/.local/share/...``). The store holds the device identity, prekeys and
Signal sessions. The client starts the encrypted session automatically when
that file already exists; an ordinary installation with no store does not
create a device. ``get_devices(user_id=None)`` returns the session store's
cached ``DeviceInfo`` tuple for that user (or the account itself) without
issuing new discovery requests.

Enrollment is explicit. Construct the client with ``e2ee=True``:

.. code-block:: python

   client = Client(cookies_file_path="cookies.json", e2ee=True)

On the first run with no device store, that registers a device; later runs
reuse the same store. Auto-detection (a store already on disk) and every
reconnect never register. For full control over the store path or timeouts,
pass ``e2ee_config=E2EESessionConfig(...)``, or use the advanced
``client.messenger.e2ee_session(...)`` context manager.

Once a device is registered the same store must be reused; do not copy or
regenerate it casually. Passing ``e2ee=False`` disables encrypted messaging for
that client, and an encrypted thread then fails instead of falling back to
plaintext.

When a new device is registered, the client notifies its recent one-to-one
Messenger conversations that the account's device list changed, so their
clients refresh cached device lists. This follows registration only; ordinary
reconnects and process restarts do not send the notification again.

See :doc:`e2ee-device-store` for the database layout, schema tables, security
rules, backup guidance and manual-session details.

Provisioning an encrypted thread (manual)
-----------------------------------------

An encrypted one-to-one thread usually already exists by the time you talk to
someone. If you need to start an encrypted thread with a user who does not have
one yet, call ``provision_e2ee_thread(user_id)`` yourself — nothing in the
client calls it automatically:

.. code-block:: python

   await client.messenger.provision_e2ee_thread(user_id)

It submits Lightspeed task 388 (``CreateWhatsAppThreadTask``) for the user's
numeric Messenger id, then submits any ``issueNewTask`` follow-ups the server
returns (task 209 carries the thread-create payload). It requires a connected
Messenger transport (``connect()`` or ``start_listening()``) because the
request goes through ``/ls_req``. On success it returns
``E2EEThreadProvisioned(offline_thread_key, request_count)`` and clears the
cached routing state, so a later ``resolve_thread`` or ``send_message`` sees
the new thread.

``provision_e2ee_thread`` starts at task 388. It does not send the initial
Messenger thread-create task (209, ``sync_group: 1``) that the Messenger web
flow sends before 388 when creating a brand-new DM; use it when the Messenger
conversation exists and needs its encrypted mapping provisioned.
