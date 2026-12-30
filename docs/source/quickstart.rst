Quick Start Guide
=================

This guide gets you from cookie export to a running bot. For alternative
styles (subclassing, async context managers, manual listeners) see the
:ref:`starter examples <starter-usage-patterns>` on the home page and
:doc:`examples`.

Prerequisites
-------------

- Python 3.10 or higher
- A Facebook account to use as the client (a test/unused account is safer)
- Basic knowledge of ``async``/``await`` in Python

Installation
------------

.. code-block:: bash

   pip install fbchat-muqit

Account login and cookies
-------------------------

fbchat-muqit authenticates with cookies exported from a logged-in browser
session; email/password login is not used.

1. Log in to Facebook in your browser.
2. Install the `C3C cookie extension
   <https://github.com/c3cbot/c3c-ufc-utility>`_.
3. Open the extension on the Facebook tab and copy the exported cookies.
4. Save the JSON as ``cookies.json`` next to your script.

Keep ``cookies.json`` private. If you log out or change the password, the
cookies become invalid and you need a fresh export. See
:ref:`how Facebook cookies work <facebook-cookies>` below.

Your first bot
--------------

This bot listens for ordinary and end-to-end encrypted messages, prints the
users it has chatted with when listening starts, and echoes incoming text.
``client.messenger.send_message`` selects the correct transport for each
thread automatically.

.. code-block:: python

  from fbchat_muqit import Client, EventType

  client = Client(cookies_file_path="cookies.json")

  @client.events.event(EventType.LISTENING)
  async def on_listening():
      print(f"I'm online. Account name: {client.name} and uid: {client.uid}")
      all_users = await client.messenger.fetch_all_users()
      for user_id, user_data in all_users.items():
          print(f"User Id: {user_id} and user name {user_data.name}")

  @client.events.message_handler
  async def on_message(message):
      # Avoid reply loops: ignore messages sent by this account.
      if message.sender_id != client.uid and message.body is not None:
          if message.body.startswith("/send image"):
              await client.messenger.send_message(
                  "sending please wait...", message.thread_id
              )
              await client.messenger.send_image(
                  message.thread_id,
                  "/path/to/my_picture.png",
                  caption="here you go",
              )
          else:
              await client.messenger.send_message(message.body, message.thread_id)

  client.run()

``message.body`` is the text or media caption. The same canonical
``Message`` class is delivered for ordinary and encrypted chats with
``message.id``, ``message.thread_id``, ``message.sender_id``,
``message.attachments``, ``message.replied_to`` and ``message.is_e2ee``.
Encrypted-only details live in ``message.e2ee_metadata``; encrypted attachments
carry a ``media`` descriptor instead of a plaintext URL. See
:doc:`guides/transports-and-capabilities` for the capability matrix and
:doc:`guides/model-migration` for the canonical model mapping.

Running the script:

.. code-block:: bash

  python3 test.py

If login succeeds, use another account to send a message in a one-to-one chat
or group. The bot should print the event and echo the message.

Sending without listening
-------------------------

For HTTP-only scripts (no live events), ``async with Client(...)`` authenticates
the HTTP session and closes it on exit. You can send messages, fetch history
and call other operations directly:

.. code-block:: python

  import asyncio
  from fbchat_muqit import Client


  async def main():
      async with Client(cookies_file_path="cookies.json") as client:
          sent_id = await client.messenger.send_message(
              "Hello!", thread_id="123456789"
          )
          print("accepted message id:", sent_id)

          messages = await client.messenger.fetch_thread_messages(
              thread_id="123456789", message_limit=10
          )
          for message in messages or []:
              print(message.sender_id, message.text)


  asyncio.run(main())

``async with Client(...)`` starts HTTP authentication only, not live
listening. For receiving in an async program, call ``await client.listen()``
inside the context, or build the client and call ``await client.connect()``
followed by ``await client.close()`` when finished. ``client.run()`` is the
blocking synchronous entry point that listens until stopped.

Encrypted (E2EE) messaging
--------------------------

No extra setup is required if an E2EE device store already exists for the
account. To enroll a new device on first run, pass ``e2ee=True``:

.. code-block:: python

  from fbchat_muqit import Client

  client = Client(cookies_file_path="cookies.json", e2ee=True)

The store defaults to
``$XDG_DATA_HOME/fbchat-muqit/e2ee/<uid>.sqlite`` (or
``~/.local/share/fbchat-muqit/e2ee/<uid>.sqlite``). To select an explicit
database path, pass an :class:`~fbchat_muqit.E2EESessionConfig`:

.. code-block:: python

  from pathlib import Path
  from fbchat_muqit import Client, E2EESessionConfig

  store = Path.home() / ".local/share/fbchat-muqit/e2ee/1234567890.sqlite"
  client = Client(
      cookies_file_path="cookies.json",
      e2ee_config=E2EESessionConfig(store_path=store),
  )

The SQLite database holds the device private keys, prekeys and Signal
sessions; it is shared by all encrypted threads for that account and device.
Treat it as secret, reuse the same file across runs, and never run two clients
on the same store simultaneously. See :doc:`guides/e2ee-device-store` for the
full schema, security notes and lifecycle.

.. _facebook-cookies:

Understanding Facebook cookies
------------------------------

Facebook stores a browser login in cookies such as ``c_user``, ``xs``,
``datr`` and ``fr``. fbchat-muqit sends the exported cookies with its requests
instead of asking for your email and password. This lets the library act as
the logged-in account for sending and receiving.

Cookies are temporary credentials. If they expire or are invalidated (logging
out, changing password, security checks), export fresh cookies and replace your
cookie file.

.. important:: Keep ``cookies.json`` private. Anyone with the cookies can
   access the account.

Next steps
----------

- :doc:`guides/handling-events` — decorator, listener and subclass patterns.
- :doc:`guides/e2ee-device-store` — E2EE SQLite database, schema and safety.
- :doc:`guides/transports-and-capabilities` — what works on each transport.
- :doc:`examples` — richer end-to-end examples.
- :doc:`api/client` — lifecycle and client API reference.
