Client
======

.. autoclass:: fbchat_muqit.Client
   :no-members:
   :show-inheritance:

Overview
--------

``Client`` is the composition root for one Facebook account. It owns
authentication, the HTTP session, lifecycle and the event queue, and exposes
three collaborators:

- ``client.messenger`` — :class:`~fbchat_muqit.MessengerClient`:
  ordinary and encrypted Messenger operations. See
  :doc:`/api/messenger-client`.
- ``client.facebook`` — :class:`~fbchat_muqit.FacebookClient`: posts, photo
  uploads, post reactions and friend management. See
  :doc:`/api/facebook-client`.
- ``client.events`` — :class:`~fbchat_muqit.EventDispatcher`: event
  decorators, listeners and dispatch. See :doc:`/api/events`.

Call methods through those attributes, for example
``client.messenger.send_message(...)``,
``client.facebook.publish_post(...)`` and
``@client.events.message_handler``. The former root-level feature methods and
``@client.event`` / ``@client.message_handler`` decorators were removed in the
composition API.

Quick example
-------------

.. code-block:: python

  from fbchat_muqit import Client, Message

  client = Client(cookies_file_path="cookies.json")

  @client.events.message_handler
  async def on_message(message: Message):
      if message.sender_id != client.uid and message.body:
          await client.messenger.send_message(message.body, message.thread_id)

  client.run()

For synchronous, asynchronous, decorator and subclass usage patterns see the
:ref:`starter examples <starter-usage-patterns>` and :doc:`/examples`.

Session management
------------------

.. automethod:: fbchat_muqit.Client.__init__
   :no-index:
.. automethod:: fbchat_muqit.Client.start
.. automethod:: fbchat_muqit.Client.connect
.. automethod:: fbchat_muqit.Client.start_listening
.. automethod:: fbchat_muqit.Client.listen
.. automethod:: fbchat_muqit.Client.stop_listening
.. automethod:: fbchat_muqit.Client.close
.. automethod:: fbchat_muqit.Client.run

``start()`` authenticates over HTTP only. ``connect()`` (and its alias
``start_listening()``) opens the live services enabled for the client and
returns once they are up; repeated calls are safe. ``listen()`` connects and
waits until the client is stopped or a required service fails permanently.
``stop_listening()`` closes live services while keeping the authenticated HTTP
session open; ``close()`` releases everything and is idempotent.

Composition attributes
----------------------

``client.messenger``
   :class:`~fbchat_muqit.MessengerClient` instance.
``client.facebook``
   :class:`~fbchat_muqit.FacebookClient` instance.
``client.events``
   :class:`~fbchat_muqit.EventDispatcher` instance.
``client.logger``
   Client logger.

Properties
----------

.. autoproperty:: fbchat_muqit.Client.uid
.. autoproperty:: fbchat_muqit.Client.name

Presence
--------

.. automethod:: fbchat_muqit.Client.set_availability
.. automethod:: fbchat_muqit.Client.get_presence
.. automethod:: fbchat_muqit.Client.get_presence_map
.. automethod:: fbchat_muqit.Client.get_contact_presence

``set_availability`` accepts :class:`fbchat_muqit.dgw.Availability`
(``ACTIVE``, ``IDLE`` or ``OFFLINE``) and returns whether the server
acknowledged the update. Presence reads return the last observed snapshot and
never issue a network request.

See also
--------

- :doc:`/quickstart`
- :doc:`/guides/handling-events`
- :doc:`/guides/transports-and-capabilities`
- :doc:`/guides/e2ee-device-store`
- :doc:`/api/messenger-client`
- :doc:`/api/facebook-client`
