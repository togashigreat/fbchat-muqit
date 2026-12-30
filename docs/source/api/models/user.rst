User models
===========

.. autoclass:: fbchat_muqit.User
   :members:
   :undoc-members:
   :show-inheritance:

Fields
------

``User`` is a frozen ``msgspec.Struct`` parsed from GraphQL user/thread
payloads. It exposes ``id``, ``name``, ``first_name``, ``username``,
``gender``, ``url``, ``is_friend``, ``is_blocked``, ``image`` (a ``Value``
string wrapper or ``None``) and ``alternate_name``. Convert ``image`` or any
``Value`` field with ``str(...)`` before using it as a URL string.

Examples
--------

Fetching one or more users:

.. code-block:: python

   import asyncio
   from fbchat_muqit import Client


   async def main():
       async with Client(cookies_file_path="cookies.json") as client:
           users = await client.messenger.fetch_user_info("100001234567890")
           user = users["100001234567890"]
           print(user.name, user.first_name, user.username, user.is_friend)
           if user.image:
               print("profile picture:", str(user.image))

           many = await client.messenger.fetch_user_info(
               "100001234567890",
               "100009876543210",
           )
           for user_id, info in many.items():
               print(user_id, info.name)


   asyncio.run(main())

Fetching all users the account has chatted with:

.. code-block:: python

   async with Client(cookies_file_path="cookies.json") as client:
       all_users = await client.messenger.fetch_all_users()
       friends = {
           user_id: user
           for user_id, user in all_users.items()
           if user.is_friend
       }
       print(f"{len(all_users)} users, {len(friends)} friends")

Fetching participants of a thread:

.. code-block:: python

   threads = await client.messenger.fetch_thread_info([thread_id])
   thread = threads[0]
   participant_ids = [user.id for user in thread.all_participants]
   users = await client.messenger.fetch_user_info(*participant_ids)

``all_participants`` is populated when the server's thread view includes
participant nodes; for one-to-one threads it may be an empty tuple. Do not
issue extra network calls in hot event handlers just to resolve names; use a
small local cache if you need display names.

See also
--------

- :doc:`thread`
- :doc:`message`
- :doc:`../messenger-client`
- :doc:`/guides/handling-events`
