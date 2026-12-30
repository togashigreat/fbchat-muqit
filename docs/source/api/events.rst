Event Dispatcher
================

The event dispatcher owns listener registration and dispatch. ``Client``
creates one and exposes it as ``client.events``. Register handlers with
``@client.events.event(...)`` or ``@client.events.message_handler``, add and
remove callbacks with the methods below, or subclass
:class:`~fbchat_muqit.Client` and override ``on_*`` hooks.

.. autoclass:: fbchat_muqit.EventDispatcher
   :no-members:
   :show-inheritance:

Registration API
----------------

.. automethod:: fbchat_muqit.EventDispatcher.event
.. automethod:: fbchat_muqit.EventDispatcher.message_handler
.. automethod:: fbchat_muqit.EventDispatcher.add_listener
.. automethod:: fbchat_muqit.EventDispatcher.remove_listener

Event types
-----------

.. autoclass:: fbchat_muqit.EventType
   :members:
   :undoc-members:

.. autodata:: fbchat_muqit.EventCallback

Handlers may be async functions or plain functions (plain functions run in a
worker thread). Exceptions in a handler are logged and do not stop the receive
loop. Events are delivered only while the client is listening.

See :doc:`/guides/handling-events` for usage patterns, subclass hook names and
the event payload table.
