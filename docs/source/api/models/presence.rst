Presence models
===============

Presence is delivered over a dedicated contact-presence stream as well as the
legacy MQTT presence topic. The current public client API surfaces contact
presence on ``EventType.CONTACT_PRESENCE`` and through root client helpers.

.. autoclass:: fbchat_muqit.dgw.presence.PresenceUpdate
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.dgw.Availability
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.dgw.ContactStatus
   :members:
   :undoc-members:

Legacy MQTT presence models
---------------------------

``EventType.PRESENCE`` still carries these older models from the ordinary
``/orca_presence`` topic:

.. autoclass:: fbchat_muqit.Presence
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.UserStatus
   :members:
   :undoc-members:
   :show-inheritance:

Examples
--------

Reading and receiving contact presence:

.. code-block:: python

   from fbchat_muqit import Client, EventType
   from fbchat_muqit.dgw import Availability, PresenceUpdate

   client = Client(cookies_file_path="cookies.json", online=True)

   @client.events.event(EventType.CONTACT_PRESENCE)
   async def on_presence(updates: dict[str, PresenceUpdate]):
       for user_id, update in updates.items():
           state = "online" if update.status > 0 else "offline"
           print(user_id, state, "last active:", update.last_active)

   @client.events.event(EventType.LISTENING)
   async def on_listening():
       await client.set_availability(Availability.ACTIVE)

   client.run()

Synchronous snapshot reads never issue network requests:

.. code-block:: python

   status = client.get_presence("100001111111111")
   everyone = client.get_presence_map()
   some = client.get_contact_presence("100001111111111", "100002222222222")

``PresenceUpdate`` has ``user_id``, integer ``status`` (``0`` inactive,
``2`` active in the contact enum), optional ``last_active`` /
``capabilities`` and the raw payload dict. ``Availability`` controls the
account's advertised state: ``ACTIVE``, ``IDLE`` or ``OFFLINE``.

See also
--------

- :doc:`../client` — ``set_availability`` and presence reads
- :doc:`/guides/handling-events`
- :doc:`/guides/transports-and-capabilities`
