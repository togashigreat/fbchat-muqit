Messenger Client
================

.. autoclass:: fbchat_muqit.MessengerClient
   :no-members:
   :show-inheritance:

Overview
--------

``MessengerClient`` handles all Messenger operations, ordinary and
end-to-end encrypted. ``Client`` owns one at ``client.messenger``; call
methods such as ``client.messenger.send_message(...)`` and
``client.messenger.send_contact(...)`` there. Thread routing is automatic:
the thread is classified on the server and encrypted threads use the managed
E2EE session, while ordinary threads use MQTT/GraphQL.

Most send and action methods raise :class:`~fbchat_muqit.MessageNotSentError`
when nothing was submitted and :class:`~fbchat_muqit.MessageDeliveryUnknownError`
when a submission has no positive acknowledgement. See
:doc:`/guides/transports-and-capabilities` for full routing, media and action
rules.

Sending messages and media
--------------------------

.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_message
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.forward_message
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_link_share
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_media
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_media_group
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_image
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_video
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_gif
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_audio
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_document
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_sticker
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_contact
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_quick_reaction
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_files
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_files_from_path
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.send_files_from_url
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.uploadFiles
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.download
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.download_media

``send_files*``, ``send_quick_reaction`` and ``send_link_share`` ordinary
behavior uses the legacy ordinary Messenger tasks directly. For new code
prefer ``send_message`` / ``send_media`` / ``send_image`` etc., which route
both transports; ``send_files*`` are ordinary-thread helpers. Inbound media is
never downloaded automatically; call ``download_media(message)`` explicitly.

Message interactions
--------------------

.. automethod:: fbchat_muqit.messenger.client.MessengerClient.react
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.unreact
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.unsend
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.edit_message
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.pin_message

These action methods return an :class:`~fbchat_muqit.ActionResult`; see the
model reference at :doc:`/api/models/message`.

Thread routing and E2EE
-----------------------

.. automethod:: fbchat_muqit.messenger.client.MessengerClient.resolve_thread
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.is_encrypted
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.get_devices
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.provision_e2ee_thread
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.e2ee_session
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.message_offline_threading_id

Encrypted device storage and configuration are described in
:doc:`/guides/e2ee-device-store`; the advanced manual-session API is also
summarized in :doc:`/api/e2ee`.

Reading messages and data
-------------------------

.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_thread_list
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_thread_info
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_thread_messages
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_message_info
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_user_info
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_all_users
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_thread_themes
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.fetch_sticker_pack
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.get_pinned_messages
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.get_thread_settings
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.get_thread_state
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.search_message

``get_thread_settings`` is ordinary-only and raises
``E2EEThreadSettingsUnavailable`` for encrypted threads. ``get_thread_state``
and ``get_pinned_messages`` support E2EE threads by reading Lightspeed
snapshots. ``fetch_thread_messages`` returns server-visible history for both
transports, not a decrypted archive of encrypted content.

Thread management
-----------------

.. automethod:: fbchat_muqit.messenger.client.MessengerClient.create_group_thread
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_thread_name
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_thread_image
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_thread_theme
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_thread_emoji
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_nickname

Thread settings and participants
--------------------------------

.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_thread_approval
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_thread_message_share
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.change_read_receipts
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.mute_thread
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.unmute_thread
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.add_participants
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.remove_participant
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.set_thread_admin

Receipts, typing and user actions
---------------------------------

.. automethod:: fbchat_muqit.messenger.client.MessengerClient.mark_read
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.mark_as_read
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.mark_as_unread
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.typing
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.restrict_user
.. automethod:: fbchat_muqit.messenger.client.MessengerClient.accept_friend_request

See also
--------

- :doc:`/guides/transports-and-capabilities`
- :doc:`/guides/handling-events`
- :doc:`/guides/e2ee-device-store`
- :doc:`/api/models/index`
