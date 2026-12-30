Thread action models
====================

Payloads for group/thread administration, settings and folder events delivered
through ``client.events``.

Participant events
------------------

.. autoclass:: fbchat_muqit.ParticipantsAdded
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ParticipantLeft
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.addedParticipant
   :members:
   :undoc-members:
   :show-inheritance:

Admin events
------------

.. autoclass:: fbchat_muqit.AdminAdded
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.AdminRemoved
   :members:
   :undoc-members:
   :show-inheritance:

Thread settings events
----------------------

.. autoclass:: fbchat_muqit.ThreadName
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadTheme
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadEmoji
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadNickname
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadMagicWord
   :members:
   :undoc-members:
   :show-inheritance:

Approval, join and sharing events
---------------------------------

.. autoclass:: fbchat_muqit.ApprovalMode
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ApprovalQueue
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ApprovedUser
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.JoinableMode
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadMessageSharing
   :members:
   :undoc-members:
   :show-inheritance:

Message pin events
------------------

.. autoclass:: fbchat_muqit.ThreadMessagePin
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadMessageUnPin
   :members:
   :undoc-members:
   :show-inheritance:

Thread/folder and mute events
-----------------------------

.. autoclass:: fbchat_muqit.ThreadAction
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadFolderMove
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadDelete
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.MuteThread
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadMuteSettings
   :members:
   :undoc-members:
   :show-inheritance:

Viewer status and fetch events
------------------------------

.. autoclass:: fbchat_muqit.ChangeViwerStatus
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ForcedFetch
   :members:
   :undoc-members:
   :show-inheritance:

Event reference
---------------

.. list-table::
   :header-rows: 1
   :widths: 42 30 28

   * - EventType
     - Args
     - Subclass hook
   * - ``ADMIN_ADDED``
     - ``AdminAdded, MessageData``
     - ``on_admin_added``
   * - ``ADMIN_REMOVED``
     - ``AdminRemoved``
     - ``on_admin_removed``
   * - ``PARTICIPANT_JOINED``
     - ``ParticipantsAdded``
     - ``on_participant_joined``
   * - ``PARTICIPANT_LEFT``
     - ``ParticipantLeft``
     - ``on_participant_left``
   * - ``THREAD_NAME_CHANGE``
     - ``ThreadName``
     - ``on_thread_name_change``
   * - ``THREAD_THEME_CHANGE``
     - ``ThreadTheme, MessageData``
     - ``on_theme_change``
   * - ``THREAD_EMOJI_CHANGE``
     - ``ThreadEmoji, MessageData``
     - ``on_emoji_change``
   * - ``THREAD_NICKNAME_CHANGE``
     - ``ThreadNickname, MessageData``
     - ``on_nickname_change``
   * - ``THREAD_MAGIC_WORDS_CHANGE``
     - ``ThreadMagicWord, MessageData``
     - ``on_magic_words_change``
   * - ``THREAD_MESSAGE_SHARING_CHANGE``
     - ``ThreadMessageSharing, MessageData``
     - ``on_message_sharing_change``
   * - ``THREAD_APPROVAL_MODE_CHANGE``
     - ``ApprovalMode``
     - ``on_approval_mode_change``
   * - ``THREAD_APPROVAL_QUEUE``
     - ``ApprovalQueue``
     - ``on_approval_queue``
   * - ``MESSAGE_PINNED``
     - ``ThreadMessagePin, MessageData``
     - ``on_message_pinned``
   * - ``MESSAGE_UNPINNED``
     - ``ThreadMessageUnPin, MessageData``
     - ``on_message_unpinned``
   * - ``THREAD_MUTE``
     - ``MuteThread``
     - ``on_thread_mute``
   * - ``THREAD_MUTE_SETTINGS``
     - ``ThreadMuteSettings``
     - ``on_thread_mute_settings``
   * - ``THREAD_ACTION``
     - ``ThreadAction``
     - ``on_thread_action``
   * - ``THREAD_FOLDER_MOVE``
     - ``ThreadFolderMove``
     - ``on_thread_folder_move``
   * - ``THREAD_DELETE``
     - ``ThreadDelete``
     - ``on_thread_delete``
   * - ``VIEWER_STATUS_CHANGE``
     - ``ChangeViwerStatus``
     - ``on_viewer_status_change``

Examples
--------

.. code-block:: python

   from fbchat_muqit import (
       Client,
       EventType,
       MessageData,
       ParticipantsAdded,
       ThreadName,
   )

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.PARTICIPANT_JOINED)
   async def on_member_added(event: ParticipantsAdded):
       thread_id = str(event.messageMetadata.thread_id)
       names = ", ".join(user.name for user in event.added_participants)
       await client.messenger.send_message(f"Welcome {names}!", thread_id)

   @client.events.event(EventType.THREAD_NAME_CHANGE)
   async def on_name_changed(event: ThreadName):
       print("renamed to", event.name, "in", event.messageMetadata.thread_id)

   @client.events.event(EventType.MESSAGE_PINNED)
   async def on_pinned(event, message: MessageData):
       print("pinned", event.message_id, "in", message.thread_id)

   client.run()

``MessageData.thread_id`` and other fields may be wrapped in a
``msgspec``-like ``Value`` string helper; convert with ``str(...)`` when
passing them to other APIs. Many group admin events carry a second
``MessageData`` argument with the acting user, timestamp and thread metadata.

See also
--------

- :doc:`thread`
- :doc:`message`
- :doc:`../messenger-client`
- :doc:`/guides/handling-events`
