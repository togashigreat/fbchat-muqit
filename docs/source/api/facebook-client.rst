Facebook Client
===============

.. autoclass:: fbchat_muqit.FacebookClient
   :no-members:
   :show-inheritance:

Overview
--------

``FacebookClient`` handles Facebook account operations unrelated to Messenger
threads. ``Client`` owns one at ``client.facebook`` and shares authentication
and the HTTP session with the root client. Use ``client.facebook.publish_post``,
``client.facebook.upload_photo`` and the methods below.

Posts and uploads
-----------------

.. automethod:: fbchat_muqit.facebook.client.FacebookClient.publish_post
.. automethod:: fbchat_muqit.facebook.client.FacebookClient.react_to_post
.. automethod:: fbchat_muqit.facebook.client.FacebookClient.upload_photo
.. automethod:: fbchat_muqit.facebook.client.FacebookClient.upload_photos

Friend management
-----------------

.. automethod:: fbchat_muqit.facebook.client.FacebookClient.send_friend_request
.. automethod:: fbchat_muqit.facebook.client.FacebookClient.manage_friend_request
.. automethod:: fbchat_muqit.facebook.client.FacebookClient.cancel_friend_request
.. automethod:: fbchat_muqit.facebook.client.FacebookClient.unfriend

Enums
-----

``FBReaction`` and ``Audience`` can be imported from their defining modules:

.. autoclass:: fbchat_muqit.facebook.client.FBReaction
   :members:
   :undoc-members:

.. autoclass:: fbchat_muqit.facebook.response_parser.Audience
   :members:
   :undoc-members:

Example
-------

.. code-block:: python

  import asyncio
  from fbchat_muqit import Client
  from fbchat_muqit.facebook.client import FBReaction
  from fbchat_muqit.facebook.response_parser import Audience


  async def main():
      async with Client(cookies_file_path="cookies.json") as client:
          post_id = await client.facebook.publish_post(
              text="Hello from fbchat-muqit",
              image_paths=["photo.jpg"],
              audience=Audience.FRIENDS,
          )
          await client.facebook.react_to_post(
              feedback_id=post_id, reaction=FBReaction.LOVE
          )


  asyncio.run(main())

See also
--------

- :doc:`/api/client`
- :doc:`/examples`
- :doc:`/guides/handling-events`
