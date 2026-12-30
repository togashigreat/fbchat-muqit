Thread models
=============

Classes representing conversations, thread folders and the read-only thread
state returned by Lightspeed-backed helpers.

.. autoclass:: fbchat_muqit.Thread
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThreadType
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.ThreadFolder
   :members:
   :undoc-members:

Thread state models
-------------------

These small value objects are returned by ``get_pinned_messages``,
``get_thread_settings`` and ``get_thread_state``. They are not cached across
calls.

.. autoclass:: fbchat_muqit.PinnedMessage
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.ThreadSettings
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.ThreadState
   :members:
   :undoc-members:

Examples
--------

Listing threads and checking routing:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client, ThreadFolder


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           threads = await client.messenger.fetch_thread_list(
               limit=10, thread_folder=ThreadFolder.INBOX
           )
           for thread in threads:
               print(
                   thread.thread_id,
                   thread.name,
                   thread.thread_type.name,
                   "E2EE" if thread.is_e2ee else thread.folder.value,
               )

           thread = await client.messenger.resolve_thread("123456789")
           print("encrypted send:", thread.is_e2ee)


   asyncio.run(main())

Reading pins and settings:

.. code-block:: python

   pins = await client.messenger.get_pinned_messages(thread_id)
   state = await client.messenger.get_thread_state(thread_id)
   settings = await client.messenger.get_thread_settings(thread_id)

``Thread.folder`` is ``ThreadFolder.E2EE`` for an encrypted thread and
``Thread.is_e2ee`` is true for it. ``get_thread_settings`` works for ordinary
threads only and raises ``E2EEThreadSettingsUnavailable`` for encrypted ones;
``get_thread_state`` and ``get_pinned_messages`` support both transports
(reading E2EE values from Lightspeed snapshots).

See also
--------

- :doc:`message`
- :doc:`user`
- :doc:`../messenger-client`
- :doc:`/guides/transports-and-capabilities`
