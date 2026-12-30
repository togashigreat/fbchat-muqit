Notification models
===================

Facebook notification and friend-request payloads delivered while the client
is listening.

.. autoclass:: fbchat_muqit.friendRequestList
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.friendUpdated
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.FriendRequestState
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.PokeNotification
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.PageNotification
   :members:
   :undoc-members:
   :show-inheritance:

Event mapping
-------------

.. list-table::
   :header-rows: 1

   * - EventType
     - Payload
   * - ``FRIEND_REQUEST_LIST_UPDATE``
     - ``friendRequestList`` (pending/new counts)
   * - ``FRIEND_REQUEST_CHANGE``
     - ``FriendRequestState`` (``action`` is ``confirm``, ``reject`` or
       ``send``)
   * - ``POKE_NOTIFICATION``
     - ``PokeNotification``
   * - ``PAGE_NOTIFICATION``
     - ``PageNotification``

``friendUpdated`` describes a removed friend-request entry; it is retained as
a model for notification payloads.

Examples
--------

Handling friend request notifications:

.. code-block:: python

   from fbchat_muqit import (
       Client,
       EventType,
       FriendRequestState,
       friendRequestList,
   )

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.FRIEND_REQUEST_LIST_UPDATE)
   async def on_request_counts(update: friendRequestList):
       print(
           "pending:",
           update.friend_requests,
           "new:",
           update.new_friend_request,
       )

   @client.events.event(EventType.FRIEND_REQUEST_CHANGE)
   async def on_request_change(event: FriendRequestState):
       print(event.user_id, event.action)

   client.run()

Handling a poke and a page notification:

.. code-block:: python

   from fbchat_muqit import (
       Client,
       EventType,
       PageNotification,
       PokeNotification,
   )

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.POKE_NOTIFICATION)
   async def on_poke(event: PokeNotification):
       print(event.user_poked, "poked you at", event.poke_time)

   @client.events.event(EventType.PAGE_NOTIFICATION)
   async def on_page(event: PageNotification):
       print(event.page_name, event.title, event.text, "from", event.sender_id)

   client.run()

The subclass hook for ``EventType.POKE_NOTIFICATION`` is
``on_poke_nofification`` because the enum keeps its historic value
``"poke_nofification"``; decorators with the enum do not need that spelling.

See also
--------

- :doc:`user`
- :doc:`../facebook-client`
- :doc:`/guides/handling-events`
