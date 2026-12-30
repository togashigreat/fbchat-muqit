Timestamp and receipt events
============================

Classes for read receipts, delivery receipts and thread watermark updates.
Timestamp fields on the canonical receipt models are timezone-aware UTC
``datetime`` objects (or ``None``).

.. autoclass:: fbchat_muqit.ReadReceipt
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.DeliveryReceipt
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.MarkFolderSeen
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.MarkRead
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.MarkUnread
   :members:
   :undoc-members:
   :show-inheritance:

Examples
--------

Tracking receipts from both transports:

.. code-block:: python

   from fbchat_muqit import (
       Client,
       DeliveryReceipt,
       EventType,
       ReadReceipt,
   )

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.MESSAGE_SEEN)
   async def on_seen(event: ReadReceipt):
       when = event.watermark_timestamp or event.timestamp
       print(
           event.sender_id,
           "read",
           event.message_ids,
           "in",
           event.thread_id,
           "at",
           when,
           "e2ee=",
           event.is_e2ee,
       )

   @client.events.event(EventType.MESSAGE_DELIVERED)
   async def on_delivered(event: DeliveryReceipt):
       print(event.sender_id, "received", event.message_ids, event.thread_id)

   client.run()

Ordinary read receipts may only carry a thread-level
``watermark_timestamp``; encrypted receipts name explicit ``message_ids``.
Sending receipts uses ``client.messenger.mark_read(thread_id, message_ids)``
for encrypted threads, and ``mark_as_read(thread_id)`` / ``mark_as_unread``
for ordinary threads.

Tracking mark-read/mark-unread events:

.. code-block:: python

   from fbchat_muqit import Client, EventType, MarkRead, MarkUnread

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.MARK_READ)
   async def on_mark_read(event: MarkRead):
       print("marked read:", event.thread_ids)

   @client.events.event(EventType.MARK_UNREAD)
   async def on_mark_unread(event: MarkUnread):
       print("marked unread:", event.thread_ids)

   client.run()

See also
--------

- :doc:`message`
- :doc:`thread`
- :doc:`../messenger-client`
- :doc:`/guides/handling-events`
