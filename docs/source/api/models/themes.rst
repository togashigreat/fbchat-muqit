Theme models
============

Thread themes returned by ``client.messenger.fetch_thread_themes()``.

.. autoclass:: fbchat_muqit.Theme
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.AlternativeTheme
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.Asset
   :members:
   :undoc-members:
   :show-inheritance:

Examples
--------

Listing themes and changing a thread's theme:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           themes = await client.messenger.fetch_thread_themes()
           for theme in themes[:5]:
               print(theme.id, theme.accessibility_label, theme.app_color_mode)

           if themes:
               await client.messenger.change_thread_theme(
                   thread_id="123456789",
                   theme_id=int(themes[0].id),
               )


   asyncio.run(main())

``change_thread_theme`` accepts a numeric theme id and works for ordinary and
E2EE threads (E2EE updates are sent over the DGW Lightspeed metadata sync
group). ``change_thread_emoji`` sets the thread's quick-reaction emoji;
``fetch_thread_themes`` is a read request and does not require live listening.

See also
--------

- :doc:`thread`
- :doc:`../messenger-client`
- :doc:`/guides/transports-and-capabilities`
