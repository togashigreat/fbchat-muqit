Examples
========

These examples show common ways to use fbchat-muqit. All Messenger operations
go through ``client.messenger``; the same methods route ordinary and encrypted
one-to-one threads automatically.

Echo bot with a decorator
-------------------------

This is the smallest useful bot. It ignores its own messages and echoes text
on whichever transport the thread uses.

.. code-block:: python

   from fbchat_muqit import Client

   client = Client(cookies_file_path="cookies.json")

   @client.events.message_handler
   async def on_message(message):
       if message.sender_id != client.uid and message.body:
           await client.messenger.send_message(message.body, message.thread_id)

   client.run()

Subclassing Client
------------------

Override ``on_*`` hooks on a ``Client`` subclass. Feature methods are on
``self.messenger`` and ``self.facebook``:

.. code-block:: python

   from fbchat_muqit import Client, Message, MessageReaction

   class ReplyBot(Client):
       async def on_listening(self):
           print(f"Listening as {self.name} ({self.uid})")

       async def on_message(self, message: Message):
           if message.sender_id == self.uid or not message.body:
               return
           await self.messenger.typing(message.thread_id, True)
           await self.messenger.send_message(
               text=f"You said: {message.body}",
               thread_id=message.thread_id,
               reply_to_message=message,
           )
           await self.messenger.typing(message.thread_id, False)

       async def on_message_reaction(self, event: MessageReaction):
           print(f"{event.sender_id} reacted {event.emoji!r} to {event.message_id}")

   ReplyBot(cookies_file_path="cookies.json").run()

Async lifecycle
---------------

Use ``listen()`` in an async program; it connects and waits until the client
is stopped or a required service fails. ``close()`` releases HTTP, MQTT,
presence, encrypted and dispatch resources.

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client

   async def main():
       client = Client(cookies_file_path="cookies.json")

       @client.events.message_handler
       async def on_message(message):
           print(message.thread_id, message.sender_id, message.text)

       try:
           await client.listen()
       finally:
           await client.close()

   asyncio.run(main())

Another task can call ``await client.stop_listening()`` (keeps HTTP usable) or
``await client.close()`` to end ``listen()``. ``async with Client(...) as
client:`` only authenticates HTTP and is enough for fetching or sending
without receiving.

Sending messages, media and actions
-----------------------------------

.. code-block:: python

   import asyncio
   from pathlib import Path
   from fbchat_muqit import ChatState, Client, Message

   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           thread_id = "123456789"

           # Text with a mention.
           text = "Hello Alice!"
           from fbchat_muqit import Mention

           mention = Mention(
               user_id="100001111111111",
               offset=text.index("Alice"),
               length=len("Alice"),
           )
           sent_id = await client.messenger.send_message(
               text=text,
               thread_id=thread_id,
               mentions=[mention],
           )

           # Reply to a message object; on encrypted threads this carries the
           # required author information automatically.
           await client.messenger.send_message(
               "Replying to you",
               thread_id=thread_id,
               reply_to_message=sent_id,
               reply_to_sender=client.uid,  # only needed when passing a bare id
           )

           # Typing state (ordinary and encrypted). ChatState.RECORDING_AUDIO
           # is encrypted-only.
           await client.messenger.typing(thread_id, ChatState.TYPING)
           await client.messenger.typing(thread_id, ChatState.IDLE)

           # Media helpers infer ordinary/encrypted behavior from the thread.
           await client.messenger.send_image(
               thread_id, "photo.jpg", caption="One photo"
           )
           await client.messenger.send_document(thread_id, "report.pdf")

           # Contact card. For encrypted threads, display_name is required;
           # preview may be bytes or a local image path.
           await client.messenger.send_contact(
               text="Contact card",
               contact_id="100001234567890",
               thread_id=thread_id,
               display_name="Kazu",
               preview=Path("avatar.jpg"),
           )

           # React/unsend/edit return ActionResult.
           result = await client.messenger.react(
               reaction="❤️",
               message_id=sent_id,
               thread_id=thread_id,
               from_me=True,
           )
           print("accepted:", result.accepted)

   asyncio.run(main())

Handling inbound media and receipts
-----------------------------------

Inbound media is never downloaded automatically. Use ``download_media``
explicitly; it returns bytes or writes to a destination path.

.. code-block:: python

   from pathlib import Path
   from fbchat_muqit import Client, EventType, Message

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.MESSAGE)
   async def on_message(message: Message):
       if message.sender_id == client.uid or message.body is None:
           return

       await client.messenger.mark_read(message.thread_id, [message.id])

       if message.attachments:
           destination = Path(f"downloads/{message.id}.bin")
           destination.parent.mkdir(parents=True, exist_ok=True)
           path = await client.messenger.download_media(
               message, destination=destination
           )
           print("saved", path)

   @client.events.event(EventType.MESSAGE_SEEN)
   async def on_seen(receipt):
       print(
           f"{receipt.sender_id} read {receipt.message_ids} "
           f"in {receipt.thread_id} (e2ee={receipt.is_e2ee})"
       )

   @client.events.event(EventType.E2EE_EVENT)
   async def on_e2ee_failure(event):
       print(f"Could not decode encrypted stanza: {event.reason}")

   client.run()

Encrypted device store configuration
------------------------------------

Use the default per-account database when it already exists. To enroll on a
first run, pass ``e2ee=True``. To choose the SQLite file explicitly, pass an
``E2EESessionConfig``:

.. code-block:: python

   from pathlib import Path
   from fbchat_muqit import Client, E2EESessionConfig, Message

   store_path = Path.home() / ".local/share/fbchat-muqit/e2ee/1234567890.sqlite"

   client = Client(
       cookies_file_path="cookies.json",
       e2ee_config=E2EESessionConfig(
           store_path=store_path,
           allow_registration=False,  # True only when enrolling this device
       ),
   )

   @client.events.message_handler
   async def on_message(message: Message):
       if message.is_e2ee and message.sender_id != client.uid:
           print("encrypted message:", message.text, message.e2ee_metadata)

   client.run()

See :doc:`guides/e2ee-device-store` for the schema, lifecycle, security rules
and backup guidance.

Presence
--------

.. code-block:: python

   from fbchat_muqit import Client, EventType
   from fbchat_muqit.dgw import Availability, PresenceUpdate

   client = Client(cookies_file_path="cookies.json", online=True)

   @client.events.event(EventType.CONTACT_PRESENCE)
   async def on_presence(updates: dict[str, PresenceUpdate]):
       for user_id, update in updates.items():
           status = "online" if update.status > 0 else "offline"
           print(user_id, status, update.last_active)

   @client.events.event(EventType.LISTENING)
   async def on_listening():
       await client.set_availability(Availability.ACTIVE)

   client.run()

Facebook operations
-------------------

Facebook posts, uploads and friend requests live on ``client.facebook``:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client, Mention
   from fbchat_muqit.facebook.client import FBReaction
   from fbchat_muqit.facebook.response_parser import Audience

   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           post_id = await client.facebook.publish_post(
               text="Hello from fbchat-muqit",
               image_paths=["photo.jpg"],
               audience=Audience.FRIENDS,
               mentions=[
                   Mention(
                       user_id="100001111111111",
                       offset=0,
                       length=5,
                   )
               ],
           )
           print("published:", post_id)

           await client.facebook.react_to_post(
               feedback_id=post_id,
               reaction=FBReaction.LOVE,
           )

           await client.facebook.send_friend_request(["100009876543210"])

   asyncio.run(main())

Facebook post reactions, photo uploads and friend-management methods are also
documented in :doc:`api/facebook-client`.
