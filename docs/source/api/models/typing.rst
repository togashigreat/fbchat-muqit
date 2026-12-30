Typing models
=============

Typing events and outgoing chat-state signals for ordinary and encrypted
threads.

.. autoclass:: fbchat_muqit.Typing
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.TypingState
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.ChatState
   :members:
   :undoc-members:

Receiving typing events
-----------------------

.. code-block:: python

   from fbchat_muqit import Client, EventType, Typing

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.TYPING)
   async def on_typing(typing: Typing):
       state = "typing" if typing.is_typing else "idle"
       transport = "E2EE" if typing.is_e2ee else "ordinary"
       print(typing.sender_id, state, typing.thread_id, transport)

   client.run()

``Typing.state`` is a :class:`~fbchat_muqit.TypingState`
(``STARTED``, ``PAUSED`` or ``STOPPED``); ``is_typing`` is true only for
``STARTED``. ``sender_id`` and the legacy ``user_id`` property return the
same id. Encrypted typing events arrive on the same ``TYPING`` event type
with ``is_e2ee=True``.

Sending typing indicators
-------------------------

.. code-block:: python

   import asyncio
   from fbchat_muqit import ChatState, Client, ThreadType


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           thread_id = "123456789"

           await client.messenger.typing(
               thread_id,
               ChatState.TYPING,
               ThreadType.USER,
           )
           await asyncio.sleep(2)
           await client.messenger.send_message(
               "Hello! I was just typing this message.",
               thread_id=thread_id,
           )
           await client.messenger.typing(thread_id, ChatState.IDLE, ThreadType.USER)


   asyncio.run(main())

``typing`` accepts a :class:`~fbchat_muqit.ChatState` value (``TYPING``,
``IDLE`` or encrypted-only ``RECORDING_AUDIO``), a ``TypingState``, or the
legacy boolean form ``typing(thread_id, True/False)`` (or
``is_typing=True/False``). On encrypted threads the client announces E2EE
availability first, which Messenger requires before delivering chatstate.

See also
--------

- :doc:`message`
- :doc:`thread`
- :doc:`../messenger-client`
- :doc:`/guides/handling-events`
