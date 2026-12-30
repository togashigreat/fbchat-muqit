Models
======

Canonical public data models used throughout fbchat-muqit.

.. toctree::
   :maxdepth: 1

   thread
   message
   attachment
   messageData
   thread_actions
   typing
   timestamps
   presence
   notifications
   themes
   stickers
   user

Overview
--------

Ordinary and end-to-end encrypted Messenger share one canonical model hierarchy
built on ``msgspec.Struct``: ``Message``, typed attachments, mentions, replies,
receipts, reactions, unsends, edits and typing all use the same fields on both
transports. Check ``is_e2ee`` on a model when the transport matters.

- :doc:`thread` — ``Thread``, folders/types, pins/settings/state snapshots.
- :doc:`message` — ``Message``, mentions, replies, message events and actions.
- :doc:`attachment` — media/content attachments and encrypted media descriptors.
- :doc:`messageData` — metadata supplied with thread action events.
- :doc:`thread_actions` — participant, admin, settings and folder events.
- :doc:`typing` — typing events and outgoing chat states.
- :doc:`timestamps` — read/delivery receipts and mark-read/unread events.
- :doc:`presence` — contact presence and legacy MQTT presence models.
- :doc:`notifications` — friend requests, pokes and page notifications.
- :doc:`themes` — thread theme definitions.
- :doc:`stickers` — sticker pack catalog entries and image URLs.
- :doc:`user` — Facebook user profiles.

See :doc:`../../guides/model-migration` for the mapping from the former
separate E2EE models and :doc:`../../examples` for usage examples.
