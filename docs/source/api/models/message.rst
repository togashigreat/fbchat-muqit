Message models
==============

Classes for canonical messages, message events, actions and search results.
Both ordinary Messenger and end-to-end encrypted threads produce the same
:class:`~fbchat_muqit.Message` model.

Core model
----------

.. autoclass:: fbchat_muqit.Message
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.MessageType
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.TextSize
   :members:
   :undoc-members:

Mentions and replies
--------------------

.. autoclass:: fbchat_muqit.Mention
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.Mentions
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.QuotedMessage
   :members:
   :undoc-members:
   :show-inheritance:

Encrypted metadata
------------------

.. autoclass:: fbchat_muqit.E2EEMetadata
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.E2EESignalType
   :members:
   :undoc-members:

Message events
--------------

.. autoclass:: fbchat_muqit.MessageReaction
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.Reaction
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.MessageRemove
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.MessageUnsend
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.EditEvent
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.UndecryptableEvent
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.UndecryptableReason
   :members:
   :undoc-members:

Action results and outbound action models
-----------------------------------------

``react``, ``unreact``, ``unsend`` and ``edit_message`` return an
:class:`~fbchat_muqit.ActionResult`. ``accepted`` is true only for a positive
server acknowledgement; ``rejected`` and ``unknown`` distinguish a refusal from
an ambiguous submission. Acceptance is not proof that every participant's
client has rendered the change.

.. autoclass:: fbchat_muqit.ActionResult
   :members:
   :show-inheritance:

The following value objects describe outbound E2EE actions in transport-neutral
form for advanced callers. Prefer ``client.messenger.react`` / ``unsend`` /
``edit_message`` unless working with internal E2EE primitives.

.. autoclass:: fbchat_muqit.MessageAction
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.ReactionAction
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.EditAction
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.RevokeAction
   :members:
   :undoc-members:

.. autodata:: fbchat_muqit.AnyAction

.. autoclass:: fbchat_muqit.MessageProvenance
   :members:
   :undoc-members:

Search results
--------------

.. autoclass:: fbchat_muqit.MessageSearchResult
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.MessageSearchStatus
   :members:
   :undoc-members:

Examples
--------

Sending text, mentions and replies:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client, Mention


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           text = "Hello Alice!"
           mention = Mention(
               user_id="100001111111111",
               offset=text.index("Alice"),
               length=len("Alice"),
           )
           sent_id = await client.messenger.send_message(
               text=text,
               thread_id="123456789",
               mentions=[mention],
           )
           await client.messenger.send_message(
               text="Replying with the author supplied",
               thread_id="123456789",
               reply_to_message=sent_id,
               reply_to_sender=client.uid,
           )


   asyncio.run(main())

Handling incoming messages and message events:

.. code-block:: python

   from fbchat_muqit import Client, EventType, Message, MessageReaction

   client = Client(cookies_file_path="cookies.json")

   @client.events.message_handler
   async def on_message(message: Message):
       if message.sender_id == client.uid or message.body is None:
           return
       print(message.id, message.thread_id, message.text, message.is_e2ee)
       if message.replied_to:
           print("reply to:", message.replied_to.message_id)

   @client.events.event(EventType.MESSAGE_REACTION)
   async def on_reaction(event: MessageReaction):
       action = "removed" if event.removed else "added"
       print(event.sender_id, action, event.emoji, "on", event.message_id)

   client.run()

``Message.text`` and ``Message.body`` are equivalent; ``message.id`` and
``message.message_id`` are equivalent. ``replied_to`` is a
:class:`~fbchat_muqit.QuotedMessage`; the convenience properties
``replied_to_message_id`` and ``replied_to_message`` expose its id and optional
full quoted message. Encrypted metadata (``sender_device``, ``signal_type``,
``text_size``, forwarding and expiry) lives in ``message.e2ee_metadata``.

See also
--------

- :doc:`attachment`
- :doc:`thread`
- :doc:`timestamps`
- :doc:`typing`
- :doc:`../messenger-client`
- :doc:`/guides/transports-and-capabilities`
- :doc:`/guides/model-migration`
