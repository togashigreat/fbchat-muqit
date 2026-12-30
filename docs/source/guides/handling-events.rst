Handling events
===============

fbchat-muqit delivers ordinary and end-to-end encrypted events through one
:class:`~fbchat_muqit.EventDispatcher`, exposed as ``client.events``.

- ``@client.events.message_handler`` registers for
  ``EventType.INCOMING_MESSAGE`` and receives canonical
  :class:`~fbchat_muqit.Message` objects from both transports.
- ``@client.events.event(EventType.X)`` registers a handler for one event type.
- A bare ``@client.events.event`` infers the type from an ``on_<name>``
  function name; explicit event types are safer for custom names.
- A :class:`~fbchat_muqit.Client` subclass can override ``on_*`` methods
  instead of registering listeners.
- ``client.events.add_listener(event_type, callback)`` and
  ``remove_listener(event_type, callback)`` manage callbacks directly.

Events are dispatched only while the client is listening. Start listening with
``client.run()``, ``await client.listen()``, or ``await client.connect()``.
Events emitted while the client is not listening are not delivered to
callbacks.

One handler for every message
-----------------------------

``message_handler`` is the simplest way to handle incoming messages. It sees
the same canonical message model for ordinary and encrypted threads:

.. code-block:: python

  from fbchat_muqit import Client

  client = Client(cookies_file_path="cookies.json")

  @client.events.message_handler
  async def on_message(message):
      if message.sender_id != client.uid and message.body is not None:
          print(message.thread_id, message.body)

  client.run()

Common ``Message`` fields are ``id`` (also ``message_id``), ``thread_id``,
``sender_id``, ``text``/``body``, ``timestamp`` (UTC ``datetime`` or ``None``),
``message_type``, ``mentions``, ``attachments``, ``replied_to`` and
``is_e2ee``. Encrypted-only transport details (sender device, signal type,
forwarding metadata, expiry, text size) live in ``message.e2ee_metadata``.
Encrypted attachments carry a ``media`` descriptor instead of a plaintext URL.

A replayed message with the same transport flag, thread, sender and id is
delivered once. Ordinary and encrypted streams are deduplicated separately so
the same id in different transport namespaces is not treated as the same
message.

Decorator usage
---------------

Register specific event types with ``@client.events.event(EventType.X)``:

.. code-block:: python

  from fbchat_muqit import Client, EventType
  from fbchat_muqit import Message, MessageReaction, MessageUnsend

  client = Client(cookies_file_path="cookies.json")

  @client.events.event(EventType.MESSAGE)
  async def on_message(message: Message):
      if message.sender_id != client.uid and message.body:
          await client.messenger.send_message(message.body, message.thread_id)

  @client.events.event(EventType.MESSAGE_REACTION)
  async def on_reaction(event: MessageReaction):
      print(f"{event.sender_id} reacted {event.emoji!r} to {event.message_id}")

  @client.events.event(EventType.MESSAGE_UNSENT)
  async def on_unsent(event: MessageUnsend):
      print(f"{event.sender_id} unsent {event.message_id} in {event.thread_id}")

  client.run()

With no argument, ``@client.events.event`` derives the event from the
function name: ``on_message`` maps to ``EventType.MESSAGE``, ``on_typing`` to
``EventType.TYPING``, and so on. The function must start with ``on_`` and the
rest must match an ``EventType`` value. If the name does not match (for example
``on_listening_started`` or ``on_thread_theme``), pass the event type
explicitly:

.. code-block:: python

  @client.events.event(EventType.LISTENING)
  async def on_started():
      print("Listening as", client.name, client.uid)

Using ``@client.events.event(EventType.MESSAGE)`` and
``@client.events.message_handler`` are both valid; they differ only in the
registered event: ``MESSAGE`` fires once for each incoming message event,
while ``INCOMING_MESSAGE`` is the convenience bridge event. Do not register
the same callback for both unless you want it called twice.

Adding and removing listeners
-----------------------------

Callbacks can be attached and detached at runtime through ``client.events``:

.. code-block:: python

  from fbchat_muqit import Client, EventType, Message

  client = Client(cookies_file_path="cookies.json")

  async def on_message(message: Message):
      print(message.thread_id, message.text)

  client.events.add_listener(EventType.MESSAGE, on_message)

  # Later:
  removed = client.events.remove_listener(EventType.MESSAGE, on_message)

  client.run()

``add_listener`` accepts an async function (or a plain function, which runs in
a worker thread). ``remove_listener`` returns ``True`` when the callback was
present and removed.

Subclassing Client
------------------

A subclass of :class:`~fbchat_muqit.Client` can override event hooks instead
of registering callbacks. The dispatcher invokes a matching subclass method
and then any registered listeners. Feature methods are accessed through
``self.messenger`` / ``self.facebook``:

.. code-block:: python

  from fbchat_muqit import Client, Message, MessageReaction

  class MyClient(Client):
      async def on_listening(self):
          print(f"Online as {self.name} ({self.uid})")

      async def on_message(self, message: Message):
          if message.sender_id == self.uid or message.body is None:
              return
          await self.messenger.react(
              reaction="✅",
              message_id=message.id,
              thread_id=message.thread_id,
              from_me=False,  # needed on encrypted threads
          )
          await self.messenger.send_message(
              text=message.body,
              thread_id=message.thread_id,
              reply_to_message=message,
          )

      async def on_message_reaction(self, event: MessageReaction):
          print(f"{event.sender_id} -> {event.emoji}")

  MyClient(cookies_file_path="cookies.json").run()

Subclass hook names are ``on_<EventType.value>``. Most are the lowercase enum
name, including:

- ``on_listening()``
- ``on_message(message)``, ``on_incoming_message(message)``
- ``on_message_reaction(event)``, ``on_message_unsent(event)``,
  ``on_message_removed(event)``, ``on_message_edited(event)``
- ``on_message_seen(event)``, ``on_message_delivered(event)``
- ``on_typing(event)``
- ``on_thread_name_change(event)``, ``on_thread_action(event)``,
  ``on_thread_delete(event)``, ``on_thread_mute(event)``,
  ``on_thread_mute_settings(event)``
- ``on_participant_joined(event)``, ``on_participant_left(event)``
- ``on_message_pinned(event, message)``, ``on_message_unpinned(event, message)``
- ``on_theme_change(event, message)``, ``on_emoji_change(event, message)``,
  ``on_nickname_change(event, message)``,
  ``on_magic_words_change(event, message)``,
  ``on_message_sharing_change(event, message)``
- ``on_admin_added(event, message)``, ``on_admin_removed(event)``
- ``on_friend_request_change(event)``,
  ``on_friend_request_list_update(event)``
- ``on_page_notification(event)``

Use the :ref:`event reference <event-reference>` below to see the model and
arguments for each event. One legacy exception is worth noting:
``EventType.POKE_NOTIFICATION`` keeps the historic value
``"poke_nofification"``, so its subclass hook is
``on_poke_nofification(event)``. Using
``@client.events.event(EventType.POKE_NOTIFICATION)`` avoids the spelling
quirk.

Handler execution
-----------------

Handlers may be ``async def`` functions or plain functions. Plain functions
run in a worker thread via ``asyncio.to_thread`` and therefore must not touch
loop-only objects directly. Async handlers run concurrently (bounded by an
internal semaphore); an exception is logged and does not stop other handlers
or the receive loop. Keep handlers cooperative and avoid long blocking work so
shutdown and reconnects stay responsive.

Presence
--------

Contact presence is delivered separately as ``EventType.CONTACT_PRESENCE``
with a ``{user_id: PresenceUpdate}`` mapping. It is also readable without new
network requests through ``client.get_presence(user_id)``,
``client.get_presence_map()`` and ``client.get_contact_presence(*user_ids)``.
The legacy MQTT presence event remains available as ``EventType.PRESENCE``
with the older :class:`~fbchat_muqit.Presence` model.

.. _event-reference:

Event reference
---------------

The table lists events emitted by current ordinary and encrypted paths.
Encrypted actions, messages, receipts and typing reuse the canonical event
types and set ``is_e2ee=True`` on the model; check that flag when transport
matters.

.. list-table::
   :header-rows: 1
   :widths: 34 28 38

   * - ``EventType``
     - Payload
     - Notes
   * - ``LISTENING``
     - *(no arguments)*
     - Client started listening; also the subclass hook ``on_listening``.
   * - ``MESSAGE``
     - ``Message``
     - Incoming ordinary or encrypted message.
   * - ``INCOMING_MESSAGE``
     - ``Message``
     - Bridge event emitted after ``MESSAGE``; used by ``message_handler``.
   * - ``MESSAGE_BUMP``
     - ``Message``
     - Reply-bump style message delta.
   * - ``MESSAGE_REACTION``
     - ``MessageReaction``
     - Added/removed reaction; check ``removed`` and ``is_e2ee``.
   * - ``MESSAGE_UNSENT``
     - ``MessageUnsend``
     - Message revoked for everyone.
   * - ``MESSAGE_EDITED``
     - ``EditEvent``
     - Encrypted-thread edits.
   * - ``MESSAGE_REMOVE``
     - ``MessageRemove``
     - Removed for the current client only.
   * - ``MESSAGE_SEEN``
     - ``ReadReceipt``
     - Peer read receipt; ordinary may be a watermark, encrypted names ids.
   * - ``MESSAGE_DELIVERED``
     - ``DeliveryReceipt``
     - Delivery confirmation.
   * - ``MARK_READ`` / ``MARK_UNREAD``
     - ``MarkRead`` / ``MarkUnread``
     - Thread watermark actions.
   * - ``TYPING``
     - ``Typing``
     - Canonical typing state; check ``is_typing`` / ``is_e2ee``.
   * - ``CONTACT_PRESENCE``
     - ``dict[str, PresenceUpdate]``
     - From the DGW presence stream.
   * - ``PRESENCE``
     - ``Presence``
     - Legacy MQTT presence snapshot/increment.
   * - ``E2EE_EVENT``
     - ``UndecryptableEvent``
     - Encrypted stanza that could not be decrypted/interpreted.
   * - ``ADMIN_ADDED``
     - ``AdminAdded, MessageData``
     - Group admin promotion.
   * - ``ADMIN_REMOVED``
     - ``AdminRemoved``
     - Group admin demotion.
   * - ``PARTICIPANT_JOINED``
     - ``ParticipantsAdded``
     - Users added to a group/community.
   * - ``PARTICIPANT_LEFT``
     - ``ParticipantLeft``
     - User left or was removed.
   * - ``THREAD_NAME_CHANGE``
     - ``ThreadName``
     - Group renamed.
   * - ``THREAD_THEME_CHANGE``
     - ``ThreadTheme, MessageData``
     - Theme changed.
   * - ``THREAD_EMOJI_CHANGE``
     - ``ThreadEmoji, MessageData``
     - Quick reaction emoji changed.
   * - ``THREAD_NICKNAME_CHANGE``
     - ``ThreadNickname, MessageData``
     - Participant nickname changed.
   * - ``THREAD_APPROVAL_MODE_CHANGE``
     - ``ApprovalMode``
     - Join approval mode changed.
   * - ``THREAD_APPROVAL_QUEUE``
     - ``ApprovalQueue``
     - Join request added/removed.
   * - ``THREAD_MAGIC_WORDS_CHANGE``
     - ``ThreadMagicWord, MessageData``
     - Magic words changed.
   * - ``THREAD_MESSAGE_SHARING_CHANGE``
     - ``ThreadMessageSharing, MessageData``
     - Sharing permission changed.
   * - ``MESSAGE_PINNED`` / ``MESSAGE_UNPINNED``
     - ``ThreadMessagePin`` / ``ThreadMessageUnPin``, ``MessageData``
     - Pin changed.
   * - ``THREAD_MUTE``
     - ``MuteThread``
     - Mute event from legacy call/mute deltas.
   * - ``THREAD_MUTE_SETTINGS``
     - ``ThreadMuteSettings``
     - Mute expiry settings.
   * - ``THREAD_ACTION``
     - ``ThreadAction``
     - Archive/inbox folder action.
   * - ``THREAD_FOLDER_MOVE``
     - ``ThreadFolderMove``
     - Thread moved between folders.
   * - ``THREAD_DELETE``
     - ``ThreadDelete``
     - Thread(s) deleted.
   * - ``VIEWER_STATUS_CHANGE``
     - ``ChangeViwerStatus``
     - Viewer block/reply state changed.
   * - ``PAGE_NOTIFICATION``
     - ``PageNotification``
     - Message sent to the client's page.
   * - ``POKE_NOTIFICATION``
     - ``PokeNotification``
     - Poke notification (subclass hook ``on_poke_nofification``).
   * - ``FRIEND_REQUEST_CHANGE``
     - ``FriendRequestState``
     - Friend request confirmed/rejected/sent.
   * - ``FRIEND_REQUEST_LIST_UPDATE``
     - ``friendRequestList``
     - Pending/new friend request counts updated.

Additional enum members exist for legacy delta families; handle them with
explicit ``EventType`` registrations only if your deployment receives them.

See also
--------

- :doc:`transports-and-capabilities` — ordinary vs encrypted behavior.
- :doc:`e2ee-device-store` — E2EE database and lifecycle.
- :doc:`../api/events` — ``EventDispatcher`` and ``EventType`` API.
- :doc:`../api/models/index` — event payload models.
