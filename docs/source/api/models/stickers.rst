Sticker pack catalogs
=====================

Sticker pack metadata returned by ``client.messenger.fetch_sticker_pack()``.

.. autoclass:: fbchat_muqit.StickerPack
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.Sticker
   :members:
   :undoc-members:
   :show-inheritance:

Examples
--------

Listing the stickers in a pack by its pack id:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           pack = await client.messenger.fetch_sticker_pack("8297795216972862")
           if pack is None:
               print("Sticker pack not found")
               return
           print(pack.id, pack.name, len(pack.stickers))
           for sticker in pack.stickers:
               print(
                   sticker.id,
                   sticker.url,
                   sticker.width,
                   sticker.height,
                   sticker.animated,
               )


   asyncio.run(main())

``fetch_sticker_pack`` is a read-only GraphQL request and returns catalog
metadata (ids, labels, preview/animated/sprite image URLs and frame
dimensions). It does not download sticker bytes and does not resolve an
encrypted sticker attachment's ``receiver_fetch_id``.

See also
--------

- :doc:`attachment` — sticker attachments, including receiver-fetch metadata
- :doc:`../messenger-client`
- :doc:`/guides/transports-and-capabilities`
