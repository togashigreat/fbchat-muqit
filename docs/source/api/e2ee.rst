Encrypted messaging API
=======================

Most applications never need this page: configure ``Client`` with ``e2ee`` /
``e2ee_config`` and call ``client.messenger.*``. This page documents the
configuration object and advanced manual-session handle.

.. autoclass:: fbchat_muqit.E2EESessionConfig
   :no-members:

Fields
------

.. list-table::
   :header-rows: 1
   :widths: 25 20 55

   * - Field
     - Default
     - Meaning
   * - ``store_path``
     - ``None``
     - Explicit SQLite key-store path. ``None`` uses the per-account default
       ``$XDG_DATA_HOME/fbchat-muqit/e2ee/<uid>.sqlite`` (fallback
       ``~/.local/share/...``).
   * - ``endpoint``
     - ``wss://web-chat-e2ee.facebook.com/ws/chat``
     - E2EE Noise WebSocket endpoint (advanced).
   * - ``origin``
     - ``https://www.messenger.com``
     - Origin header used for the E2EE transport (advanced).
   * - ``presence``
     - ``True``
     - Send the E2EE availability/presence stanza. Required for chatstate
       (typing) delivery on encrypted threads.
   * - ``receive``
     - ``True``
     - Run the encrypted receive loop. Disabling it also disables
       notification-driven lifecycle work; the startup pass still runs.
   * - ``lifecycle``
     - ``True``
     - Run startup and background device lifecycle work (prekey publication,
       signed-prekey rotation, generation expiry, device notifications).
   * - ``allow_registration``
     - ``True``
     - Allow registering a new device when the store has no device row. Set
       ``False`` to require an existing device and fail instead of enrolling.
   * - ``lifecycle_config``
     - ``None``
     - Optional ``DeviceLifecycleConfig`` tuning for prekey watermarks,
       timeouts and notification caps.
   * - ``activate_timeout``
     - ``30.0``
     - Seconds to wait for session activation during connect.
   * - ``active_iq_timeout``
     - ``10.0``
     - Seconds to wait for the active IQ acknowledgement.

See :doc:`/guides/e2ee-device-store` for startup modes, the SQLite schema,
security requirements and backup advice.

Default store path
------------------

.. autofunction:: fbchat_muqit.e2ee.session.default_store_path

Manual session
--------------

.. autoclass:: fbchat_muqit.e2ee.session.E2EESession
   :no-members:
   :show-inheritance:

``client.messenger.e2ee_session(**kwargs)`` returns a lazy
:class:`~fbchat_muqit.e2ee.session.E2EESession` handle. It can be awaited or
used as an async context manager and accepts ``store_path``, ``store``,
``config`` and transport tuning keywords:

.. code-block:: python

  from pathlib import Path
  from fbchat_muqit import Client

  client = Client(cookies_file_path="cookies.json")
  await client.start()

  async with client.messenger.e2ee_session(
      store_path=Path("/secure/fbchat/1234567890.sqlite")
  ) as e2ee:
      devices = await e2ee.get_devices()

  await client.close()

The manual handle exposes low-level send/action methods (``send_text``,
``send_media``, ``send_media_group``, ``send_link_share``, ``download_media``,
``react``, ``unreact``, ``edit_message``, ``unsend``, ``send_chatstate``,
``mark_read``, ``get_devices``, ``wait_closed``, ``close``). Prefer
``client.messenger`` methods for routing, validation and canonical models.
Only one live E2EE session per account may run in a process; a second raises
:class:`~fbchat_muqit.E2EEAlreadyRunningError`.

Errors
------

- :class:`~fbchat_muqit.E2EEError` — base E2EE session error.
- :class:`~fbchat_muqit.E2EEAlreadyRunningError` — another live session for
  the same account exists in this process.
- :class:`~fbchat_muqit.E2EERegistrationError` — first-run registration failed
  or was disabled while no device existed.
