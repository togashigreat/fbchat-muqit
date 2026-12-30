.. fbchat-muqit documentation master file

Welcome to fbchat-muqit
=======================

**fbchat-muqit** is an asynchronous Python client for Facebook and Messenger.
One :class:`~fbchat_muqit.Client` handles ordinary Messenger threads and
end-to-end encrypted (E2EE) one-to-one threads through the same methods and
canonical models.

.. note::

   `Client` composes its features instead of inheriting them:
   use ``client.messenger`` for Messenger operations, ``client.facebook`` for
   Facebook operations and ``client.events`` for event registration.

Installation
------------

Requires Python 3.10 or newer.

.. code-block:: bash

   python3 -m pip install -U fbchat-muqit

Authentication
--------------

Save a JSON export of a logged-in browser session to ``cookies.json`` using a
cookie extension such as `C3C <https://github.com/c3cbot/c3c-ufc-utility>`_.
Keep the file private; anyone with it can act as your account. See
:doc:`quickstart` for cookie details.

.. _starter-usage-patterns:

Ways to use fbchat-muqit
------------------------

Choose the style that fits your program. All of the examples below receive
both ordinary and encrypted messages unless noted otherwise.

Decorator: one handler for every message
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``@client.events.message_handler`` registers for
``EventType.INCOMING_MESSAGE`` and receives the canonical
:class:`~fbchat_muqit.Message` model from either transport:

.. code-block:: python

   from fbchat_muqit import Client

   client = Client(cookies_file_path="cookies.json")

   @client.events.message_handler
   async def on_message(message):
       if message.sender_id != client.uid and message.body is not None:
           # Reply on whichever transport this thread uses.
           await client.messenger.send_message(message.body, message.thread_id)

   client.run()

Decorator: explicit event types
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Pass an :class:`~fbchat_muqit.EventType` to handle a specific event. This is
recommended over relying on the function name:

.. code-block:: python

   from fbchat_muqit import Client, EventType, Message, MessageReaction

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.MESSAGE)
   async def on_message(message: Message):
       if message.sender_id != client.uid and message.text:
           print(f"{message.thread_id}: {message.text}")

   @client.events.event(EventType.MESSAGE_REACTION)
   async def on_reaction(event: MessageReaction):
       print(f"{event.sender_id} reacted {event.emoji} to {event.message_id}")

   client.run()

A bare ``@client.events.event`` without an event type derives the type from
the ``on_<name>`` function name (for example ``on_message`` maps to
``EventType.MESSAGE``). Functions with custom names need an explicit
``EventType``. Use ``@client.events.event(EventType.LISTENING)`` for an
``on_listening`` hook instead of guessing.

Subclass style
~~~~~~~~~~~~~~

Subclass :class:`~fbchat_muqit.Client` and override ``on_*`` methods. The
event dispatcher checks subclass methods before its own no-op defaults;
feature methods are reached through ``self.messenger`` and
``self.facebook``:

.. code-block:: python

   from fbchat_muqit import Client, Message, MessageReaction

   class MyBot(Client):
       async def on_message(self, message: Message):
           if message.sender_id == self.uid or message.body is None:
               return
           await self.messenger.send_message(message.body, message.thread_id)

       async def on_message_reaction(self, event: MessageReaction):
           print(f"Reaction {event.emoji} on {event.message_id}")

   MyBot(cookies_file_path="cookies.json").run()

Subclass hook names follow ``on_<EventType.value>``. Most match the lowercase
enum name (``on_message``, ``on_typing``, ``on_thread_name_change``); a few
legacy values differ, such as ``EventType.POKE_NOTIFICATION`` whose value is
``"poke_nofification"``. The :doc:`guides/handling-events` guide lists the
hook names.

Async context manager
~~~~~~~~~~~~~~~~~~~~~

Use ``async with Client(...) as client`` for HTTP-only operations such as
fetching history or sending messages. It authenticates the HTTP session; it
does not start live listening:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           messages = await client.messenger.fetch_thread_messages(
               thread_id="123456789", message_limit=10
           )
           for message in messages or []:
               print(message.id, message.sender_id, message.text)


   asyncio.run(main())

Manual async lifecycle
~~~~~~~~~~~~~~~~~~~~~~

For long-running async programs, call :meth:`~fbchat_muqit.Client.listen`
(which connects, then waits until stopped or a required service fails), or
manage the lifecycle explicitly with ``connect()``, ``stop_listening()`` and
``close()``:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client


   async def main():
       client = Client(cookies_file_path="cookies.json")

       @client.events.message_handler
       async def on_message(message):
           if message.sender_id != client.uid and message.body:
               await client.messenger.send_message(message.body, message.thread_id)

       await client.connect()
       try:
           await client.listen()  # connect() is idempotent; wait until stopped
       finally:
           await client.close()


   asyncio.run(main())

In practice, calling ``await client.listen()`` directly is enough; an
external ``asyncio.Event`` or signal handler can call ``await client.close()``
or ``await client.stop_listening()`` to end it.

Listener registration without decorators
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Register and remove plain async functions directly through
``client.events``:

.. code-block:: python

   from fbchat_muqit import Client, EventType

   client = Client(cookies_file_path="cookies.json")


   async def on_message(message):
       if message.sender_id != client.uid and message.body:
           await client.messenger.send_message(message.body, message.thread_id)


   client.events.add_listener(EventType.MESSAGE, on_message)
   # client.events.remove_listener(EventType.MESSAGE, on_message)

   client.run()

Sending messages and media
--------------------------

All Messenger operations live on ``client.messenger``. The same calls work for
ordinary and E2EE threads:

.. code-block:: python

   import asyncio
   from fbchat_muqit import ChatState, Client


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           message_id = await client.messenger.send_message(
               text="Hello from fbchat-muqit!",
               thread_id="123456789",
           )

           await client.messenger.typing("123456789", ChatState.TYPING)
           await client.messenger.send_image(
               "123456789",
               "/path/to/photo.jpg",
               caption="One photo",
           )
           await client.messenger.send_contact(
               text="Contact card",
               contact_id="100001234567890",
               thread_id="123456789",
               display_name="Kazu",
           )
           await client.messenger.react("❤️", message_id, "123456789")

   asyncio.run(main())

Inbound media is never downloaded automatically. Call
``await client.messenger.download_media(message)`` explicitly; it returns
bytes or writes to ``destination``.

Encrypted messaging and the device database
-------------------------------------------

Encrypted threads are selected automatically from the thread's server-reported
folder. The client manages the Noise session and Signal state for you. E2EE
state lives in **one SQLite database per account/device**:

.. code-block:: text

   $XDG_DATA_HOME/fbchat-muqit/e2ee/<uid>.sqlite
   # fallback: ~/.local/share/fbchat-muqit/e2ee/<uid>.sqlite

On first run there is no device yet. Opt in to registration with
``e2ee=True`` (or pass an :class:`~fbchat_muqit.E2EESessionConfig`); later
runs reuse the same store. With the default ``e2ee=None`` an existing store is
detected automatically and no new device is ever registered. You can choose
the store path explicitly:

.. code-block:: python

   from pathlib import Path
   from fbchat_muqit import Client, E2EESessionConfig

   client = Client(
       cookies_file_path="cookies.json",
       e2ee_config=E2EESessionConfig(
           store_path=Path.home() / ".local/share/fbchat-muqit/e2ee/1234567890.sqlite",
           allow_registration=False,  # use True only when enrolling a new device
       ),
   )

.. warning::

   The SQLite database contains private device keys and Signal sessions. It is
   protected by file permissions (file ``0600``, directory ``0700``) but is not
   encrypted at rest. Do not commit, share or casually copy it, and do not open
   the same store from two clients/processes at once. All encrypted threads for
   an account share this single database; there is no separate file per thread.

See :doc:`guides/e2ee-device-store` for the complete schema, lifecycle,
security and backup notes, and :doc:`guides/transports-and-capabilities` for
what differs between ordinary and encrypted threads.

Key features
------------

- **Unified sending** — ``client.messenger.send_message`` routes text, media,
  replies, mentions and link previews to the right transport.
- **Canonical models** — ordinary and encrypted messages use the same
  ``Message``, attachment, receipt, reaction, editing, unsend and typing
  models; test ``is_e2ee`` when transport matters.
- **Real-time events** — messages, typing, presence, reactions, receipts,
  thread actions and notifications through `client.events`.
- **Media** — images, videos, GIFs, audio, documents, stickers and contact
  cards, with explicit inbound downloads.
- **Thread operations** — history, settings, pins, themes, participants and
  friend management.
- **E2EE one-to-one** — automatic device/prekey lifecycle, encrypted media,
  encrypted actions and thread setting updates.
- **Facebook operations** — posts, photo uploads, post reactions and friend
  requests through `client.facebook`.

Encrypted group messaging and decrypted E2EE history are not implemented;
history requests return server-visible content only.

Documentation contents
----------------------

.. toctree::
   :maxdepth: 2
   :caption: Getting Started

   installation
   quickstart

.. toctree::
   :maxdepth: 2
   :caption: Guides

   guides/handling-events
   guides/transports-and-capabilities
   guides/e2ee-device-store
   guides/model-migration
   guides/offline-e2ee-registration

.. toctree::
   :maxdepth: 2
   :caption: Examples

   examples

.. toctree::
   :maxdepth: 2
   :caption: API Reference

   api/client
   api/messenger-client
   api/facebook-client
   api/events
   api/e2ee
   api/exceptions
   api/models/index

Support and project information
-------------------------------

- **GitHub**: https://github.com/togashigreat/fbchat-muqit
- **Issues**: https://github.com/togashigreat/fbchat-muqit/issues
- **License**: GPL-3.0 (see project repository for BSD-3-Clause components)
- **Version**: |version|
- **Author**: Muhammad MuQiT

Indices and tables
==================

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
