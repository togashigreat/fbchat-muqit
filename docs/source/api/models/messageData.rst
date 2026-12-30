Message metadata model
======================

.. autoclass:: fbchat_muqit.MessageData
   :members:
   :undoc-members:
   :show-inheritance:

``MessageData`` is the metadata object attached to many thread-action and
admin events: message id, acting user id, folder, timestamp, thread key, admin
text and unsend capability. Its fields can contain ``Value`` string wrappers;
convert them with ``str(...)`` when passing ids to Messenger methods.

See also
--------

- :doc:`thread_actions`
- :doc:`../events`
- :doc:`/guides/handling-events`
