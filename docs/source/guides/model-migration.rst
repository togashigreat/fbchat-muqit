Model migration guide
=====================

Ordinary Messenger and end-to-end encrypted Messenger produce one canonical
public model hierarchy built on ``msgspec.Struct``. Protocol decoding and
cryptography remain separate internally; only the application models are
shared.

One message model
-----------------

``Message`` is returned for both ordinary and encrypted threads.  It exposes
``id`` (with ``message_id`` as a property), ``thread_id``, ``sender_id``,
``text``/``body``, ``timestamp`` (timezone-aware UTC ``datetime``),
``message_type``, ``mentions``, ``attachments``, ``reaction``, ``replied_to``
and ``is_e2ee``.

Encrypted-only transport fields live in a nested ``E2EEMetadata`` object::

    from fbchat_muqit import Message

    @client.events.message_handler
    async def on_message(message: Message):
        print(message.sender_id, message.thread_id, message.text)
        if message.is_e2ee:
            print(message.e2ee_metadata.sender_device)
            print(message.e2ee_metadata.signal_type)

Former E2EE message classes are replaced by ``Message`` content:

.. list-table::
   :header-rows: 1

   * - Former E2EE model
     - Canonical representation
   * - ``TextMessage``
     - ``Message(message_type=MessageType.TEXT)``
   * - ``ImageMessage``
     - ``Message(message_type=MessageType.IMAGE)`` with ``ImageAttachment``
   * - ``StickerMessage``
     - ``Message(message_type=MessageType.STICKER)`` with ``StickerAttachment``
   * - ``VideoMessage``
     - ``Message(message_type=MessageType.VIDEO)`` with ``VideoAttachment``
   * - ``VideoMessage(gif_playback=True)``
     - ``Message(message_type=MessageType.GIF)`` with ``GifAttachment``
   * - ``AudioMessage``
     - ``Message(message_type=MessageType.AUDIO)`` with ``AudioAttachment``
   * - ``DocumentMessage``
     - ``Message(message_type=MessageType.FILE)`` with ``FileAttachment``
   * - ``LocationMessage``
     - ``Message(message_type=MessageType.LOCATION)`` with ``LocationAttachment``
   * - ``ContactMessage`` / ``ContactsArrayMessage``
     - ``Message(message_type=MessageType.CONTACT)`` with ``ContactAttachment``
   * - ``UnsupportedMessage``
     - ``Message(message_type=MessageType.UNSUPPORTED)`` with ``UnsupportedAttachment``

Encrypted Facebook link/post/reel shares sent by the Messenger app use the
Armadillo ``extendedContentMessage`` branch; they normalize to
``Message(message_type=MessageType.EXTERNAL_URL)`` with an
``ExternalAttachment`` (``url``, ``title``, ``description``), matching ordinary
URL-preview messages.

Media captions are stored in ``Message.text``/``body``.  Ordinary attachments
keep their remote URL fields; encrypted attachments additionally carry
``media`` (a :class:`~fbchat_muqit.models.media.MediaDescriptor`) and
``encrypted_thumbnail``.  Encrypted media is downloaded only through
``await client.messenger.download_media(message)``, never by treating the descriptor as a
plaintext URL.  ``UnsupportedAttachment.application_payload`` retains the
opaque decrypted bytes and is omitted from ``repr()``.  ``MediaDescriptor``
redacts ``media_key`` from ``repr()``.

The ``models.e2ee`` package has been removed.  Import canonical models from
``fbchat_muqit`` or ``fbchat_muqit.models``; protocol-specific E2EE internals
remain under ``fbchat_muqit.e2ee``.

Standardized fields and enums
-----------------------------

- ``sender_id`` is the public sender field everywhere.  (Ordinary models
  already used it; no ``author_id`` alias was retained.)
- ``Message.timestamp``, receipt timestamps and event timestamps are
  timezone-aware UTC ``datetime`` objects or ``None``.  Ordinary wire values
  (milliseconds, seconds or numeric strings) are converted at the parser
  boundary; wire units are not exposed on the public model.
- ``Mention`` is shared: ``user_id``, ``offset``, ``length``, optional ``name``
  and optional ``mention_type``.  Ordinary wire names ``i``/``o``/``l`` are
  preserved by direct ``msgspec`` decoding.
- ``QuotedMessage`` is the one reply representation.  Encrypted replies carry a
  reference; ordinary history may also retain the full quoted ``Message`` in
  ``QuotedMessage.message``.  ``Message.replied_to_message_id`` and
  ``Message.replied_to_message`` remain read-only convenience properties.
- ``E2EContentType`` folds into ``MessageType`` (``DOCUMENT`` becomes
  ``FILE``); ``EmojiSize`` is replaced by ``TextSize``; ``TextSize``,
  ``TypingState``, ``UndecryptableReason``, ``E2EESignalType`` and
  ``MessageProvenance`` are public top-level enums.
- ``ContactCard`` is replaced by ``ContactAttachment``.
- ``ThreadType`` enum members now have distinct values (``UNKNOWN=0``,
  ``USER=1``, ``GROUP=2``, ``PAGE=3``, ``COMMUNITY=4``); previously
  ``UNKNOWN`` aliased ``PAGE`` and ``COMMUNITY`` aliased ``GROUP``.
- ``Message.reaction``, ``mentions``, ``attachments`` and receipt
  ``message_ids`` are immutable tuples.  Direct construction still accepts
  ordinary sequences and normalizes them, but canonical values are tuples.

Consolidated events
-------------------

Equivalent events now use one class and one event type; check ``is_e2ee`` on
the event to distinguish the transport:

.. list-table::
   :header-rows: 1

   * - Former models
     - Canonical model
     - Event type
   * - ordinary ``MessageReaction`` / E2EE ``ReactionEvent``
     - ``MessageReaction``
     - ``MESSAGE_REACTION``
   * - ordinary ``MessageUnsend`` / E2EE ``RevokeEvent``
     - ``MessageUnsend``
     - ``MESSAGE_UNSENT``
   * - E2EE ``EditEvent`` (no ordinary event existed)
     - ``EditEvent``
     - ``MESSAGE_EDITED``
   * - ordinary ``ReadReceipt`` / E2EE ``ReadReceiptEvent``
     - ``ReadReceipt``
     - ``MESSAGE_SEEN``
   * - ordinary ``DeliveryReceipt`` / E2EE ``DeliveryReceiptEvent``
     - ``DeliveryReceipt``
     - ``MESSAGE_DELIVERED``
   * - ordinary ``Typing`` / E2EE ``TypingEvent``
     - ``Typing``
     - ``TYPING``
   * - E2EE-only ``UndecryptableEvent``
     - ``UndecryptableEvent``
     - ``E2EE_EVENT``

``MessageReaction`` uses ``message_id``, ``sender_id`` (the reactor),
``emoji`` and ``removed`` (with ``reaction_type`` computed as a property).
``MessageUnsend`` and ``EditEvent`` use ``message_id``, ``thread_id`` and
``sender_id``.  ``ReadReceipt``/``DeliveryReceipt`` use ``thread_id``,
``sender_id`` and ``message_ids`` (ordinary read receipts also expose
``watermark_timestamp`` and ``folder``).  ``Typing`` uses ``state``
(``TypingState``) and exposes ``is_typing``.  The old properties ``id`` /
``target_message_id`` on reaction/unsend/edit events and ``user_id`` on
``Typing`` remain as read-only compatibility accessors.

``EventType.E2EE_MESSAGE`` has been removed.  Encrypted messages dispatch on
``EventType.MESSAGE`` (and the ``INCOMING_MESSAGE`` bridge) with
``Message.is_e2ee=True``.  ``EventType.E2EE_EVENT`` is reserved for
E2EE-specific outcomes with no ordinary equivalent, currently decrypt failures.
Ordinary and encrypted message IDs remain separate replay-deduplication
namespaces because the transports assign IDs in different namespaces, while
the same encrypted message replayed on encrypted paths still deduplicates.

See also
--------

- :doc:`transports-and-capabilities` — behavior differences by transport.
- :doc:`e2ee-device-store` — encrypted device database and key lifecycle.
- :doc:`../api/models/index` — reference for all canonical models.
