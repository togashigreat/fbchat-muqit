Attachment models
=================

Canonical attachment types for ordinary and encrypted messages. Ordinary
attachments carry remote URLs. Encrypted attachments carry a ``media``
:class:`~fbchat_muqit.MediaDescriptor` and optional ``encrypted_thumbnail``;
their bytes are downloaded explicitly with
``await client.messenger.download_media(message)``.

Attachment types
----------------

.. autoclass:: fbchat_muqit.AttachmentType
   :members:
   :undoc-members:

Media attachments
-----------------

.. autoclass:: fbchat_muqit.ImageAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.VideoAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.GifAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.StickerAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.AudioAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.FileAttachment
   :members:
   :undoc-members:
   :show-inheritance:

Location, contact and unsupported attachments
---------------------------------------------

.. autoclass:: fbchat_muqit.LocationAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ContactAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.UnsupportedAttachment
   :members:
   :undoc-members:
   :show-inheritance:

Facebook content attachments
----------------------------

.. autoclass:: fbchat_muqit.PostAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.SharedAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ReelAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ProfileAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ProductAttachment
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ExternalAttachment
   :members:
   :undoc-members:
   :show-inheritance:

Encrypted media descriptors
---------------------------

Some E2EE stickers sent by Messenger's own clients are server-side
receiver-fetch stickers rather than uploaded blobs. They decode as
``StickerAttachment`` with ``receiver_fetch_id``, ``mimetype`` and preview
dimensions, while ``media`` and ``encrypted_thumbnail`` remain ``None`` (so
``download_media`` cannot fetch them as a ``MediaDescriptor`` blob). When a
pack id is known, ``client.messenger.fetch_sticker_pack(pack_id)`` returns the
pack catalog metadata and image URLs described under :doc:`stickers`.

.. autoclass:: fbchat_muqit.MediaDescriptor
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.ThumbnailDescriptor
   :members:
   :undoc-members:
   :show-inheritance:

Supporting metadata classes
---------------------------

.. autoclass:: fbchat_muqit.Dimension
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.Image
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.Media
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.Author
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.GroupInfo
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.Post
   :members:
   :undoc-members:

``Attachment`` is a typing union alias over the concrete attachment classes.

Examples
--------

Inspecting inbound attachments:

.. code-block:: python

   from fbchat_muqit import (
       Client,
       EventType,
       ImageAttachment,
       VideoAttachment,
       FileAttachment,
   )

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.MESSAGE)
   async def on_message(message):
       for attachment in message.attachments:
           if isinstance(attachment, ImageAttachment):
               print("image", attachment.width, attachment.height)
               if attachment.preview:
                   print("preview:", attachment.preview.url)
           elif isinstance(attachment, VideoAttachment):
               print("video", attachment.seconds, "s")
           elif isinstance(attachment, FileAttachment):
               print("file", attachment.filename, attachment.mimetype)

   client.run()

Downloading media explicitly:

.. code-block:: python

   from pathlib import Path

   from fbchat_muqit import Client, EventType, ImageAttachment

   client = Client(cookies_file_path="cookies.json")

   @client.events.event(EventType.MESSAGE)
   async def on_message(message):
       if not message.attachments:
           return
       destination = Path("downloads") / f"{message.id}.bin"
       destination.parent.mkdir(parents=True, exist_ok=True)
       # Works for ordinary attachments (URL download) and encrypted
       # attachments (decrypt + verify).
       path = await client.messenger.download_media(
           message, destination=destination
       )
       print("saved", path)

   client.run()

Sending attachments uses the canonical helpers, which choose the thread's
transport automatically:

.. code-block:: python

   await client.messenger.send_image(
       thread_id, "photo.jpg", caption="One photo"
   )
   await client.messenger.send_document(thread_id, "report.pdf")
   await client.messenger.send_contact(
       text="Contact card",
       contact_id="100001234567890",
       thread_id=thread_id,
       display_name="Kazu",
       preview=Path("avatar.jpg"),
   )

``source`` is a local path or http(s) URL for ordinary threads (stickers use a
server sticker id on ordinary threads); encrypted threads additionally accept
raw bytes and file-like objects. ``UnsupportedAttachment``
retains the opaque decrypted payload for later interpretation and the media
descriptor redacts ``media_key`` from its ``repr()``.

See also
--------

- :doc:`message` — messages carrying attachments
- :doc:`../messenger-client` — send and download methods
- :doc:`/guides/transports-and-capabilities` — media capabilities by transport
