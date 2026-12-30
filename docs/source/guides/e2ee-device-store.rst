E2EE device store (SQLite database)
===================================

Encrypted Messenger conversations need durable per-device state: a Signal
identity, signed and one-time prekeys, Noise keys, remote identity keys and
per-peer Signal sessions. fbchat-muqit keeps this in a SQLite database so the
same registered device is reused across runs.

.. important::

   There is **one database per account/device**, not one per thread. All
   encrypted one-to-one threads for an account share that account's device
   store. If you see several ``.sqlite`` files from earlier experiments, they
   represent different simulated devices — choose one canonical file and keep
   using it.

Where the database lives
------------------------

By default the store path is derived from the logged-in account's numeric id:

.. code-block:: text

   $XDG_DATA_HOME/fbchat-muqit/e2ee/<uid>.sqlite
   # when XDG_DATA_HOME is unset:
   ~/.local/share/fbchat-muqit/e2ee/<uid>.sqlite

The library creates the directory (mode ``0700``) and database file (mode
``0600``) when needed and reasserts those permissions on every open. SQLite
WAL mode is enabled; the ``-wal`` and ``-shm`` sidecar files contain the same
secrets and are also secured to ``0600``.

You can select an explicit path with :class:`~fbchat_muqit.E2EESessionConfig`:

.. code-block:: python

   from pathlib import Path
   from fbchat_muqit import Client, E2EESessionConfig

   store_path = Path.home() / ".local/share/fbchat-muqit/e2ee/1234567890.sqlite"
   client = Client(
       cookies_file_path="cookies.json",
       e2ee_config=E2EESessionConfig(store_path=store_path),
   )

Modes of E2EE startup
---------------------

``Client`` accepts ``e2ee`` and ``e2ee_config``:

.. list-table::
   :header-rows: 1

   * - Configuration
     - Behaviour
   * - ``e2ee=None`` (default), no config
     - Starts E2EE automatically when the default store file already exists.
       An absent store means no encrypted session and **no registration**.
   * - ``e2ee=True``
     - Enables E2EE. On first run with an empty/missing store, registers a new
       device. Later runs reuse the existing device row.
   * - ``e2ee=False``
     - Disables encrypted messaging. Encrypted thread operations fail instead
       of falling back to plaintext, even if a store exists.
   * - ``e2ee_config=E2EESessionConfig(...)``
     - Enables E2EE with explicit settings. Unless ``e2ee=False`` is also
       passed, the config takes effect. ``allow_registration`` defaults to
       ``True``; set it to ``False`` for existing-store-only use.

The first-run enrollment example:

.. code-block:: python

   client = Client(cookies_file_path="cookies.json", e2ee=True)

An explicit existing-store-only example:

.. code-block:: python

   from pathlib import Path
   from fbchat_muqit import Client, E2EESessionConfig

   client = Client(
       cookies_file_path="cookies.json",
       e2ee_config=E2EESessionConfig(
           store_path=Path("/secure/fbchat/1234567890.sqlite"),
           allow_registration=False,
       ),
   )

``E2EESessionConfig`` also accepts transport timeouts (``activate_timeout``,
``active_iq_timeout``), ``presence``, ``receive``, ``lifecycle`` and
``lifecycle_config`` tuning. Normal applications should use these client
options rather than managing sessions manually.

Advanced manual session
-----------------------

``client.messenger.e2ee_session(**kwargs)`` returns a lazy session handle for
low-level or manual use:

.. code-block:: python

   from pathlib import Path
   from fbchat_muqit import Client

   client = Client(cookies_file_path="cookies.json")
   await client.start()

   async with client.messenger.e2ee_session(
       store_path=Path("/secure/fbchat/1234567890.sqlite")
   ) as e2ee:
       print(await e2ee.get_devices())

   await client.close()

Do not mix a manual session with the client-managed session for the same
account: only one live E2EE session per account is allowed in a process, and a
second open raises :class:`~fbchat_muqit.E2EEAlreadyRunningError`.

What is stored
--------------

The current schema version is **5**. Opening a store automatically applies
pending migrations inside transactions; a database written by a newer schema
is rejected with ``SchemaTooNewError``.

.. list-table::
   :header-rows: 1
   :widths: 22 55 23

   * - Table
     - Contents
     - Notes
   * - ``device``
     - One singleton row (``id = 1``): Signal ``registration_id``, identity
       keypair, signed prekey and signature/timestamp, monotonic
       ``next_prekey_id`` cursor, device id, opaque metadata JSON (account
       ``fbid``, ``device_uuid``/``facebook_uuid``), raw Noise keypair and
       ``updated_at``.
     - Legacy schema-v1 rows can have null Noise columns; newly saved devices
       always have a complete Noise pair.
   * - ``prekeys``
     - One-time prekey private/public pairs with ``uploaded`` and ``reserved``
       flags, ``created_at`` and ``generation_id``.
     - ``take_prekey`` reserves a key; upload marks it uploaded; the private
       half stays available to decrypt an inbound prekey message and is removed
       by ``remove_prekey`` after consumption. Email/upload and reservation are
       mutually exclusive.
   * - ``prekey_generations``
     - Prekey batch ``generation_id`` and ``created_at``.
     - Used to expire whole old batches while keeping recent generations.
   * - ``signed_prekeys``
     - Signed prekey id, private/public keys, signature and ``created_at``.
     - Mirrors the inline signed prekey inside the same transaction so receive
       setup can load it by id; rotation adds newer signed prekeys.
   * - ``sessions``
     - Remote Signal address, serialized session record JSON and
       ``updated_at``.
     - Ratchet state per remote device address. Deleting/losing it loses the
       ability to continue existing encrypted sessions.
   * - ``identities``
     - Trusted remote identity key per address plus ``first_seen`` and
       ``last_seen``.
     - A changed remote identity is detected and reported, never silently
       overwritten.
   * - ``recipient_devices``
     - Cached device-list metadata per remote owner/device id and
       ``refreshed_at``.
     - Invalidated when a device-list change notification arrives; used for
       fan-out and readable with ``client.messenger.get_devices()``.
   * - ``schema_version``
     - Applied migration version numbers and timestamps.
     - Used to upgrade safely and to reject future schemas.

Database from older builds may additionally contain a legacy ``sender_keys``
table. Current fbchat-muqit code never creates, reads or writes it (group
sender keys are not implemented). After stopping the client and making a
backup, it is safe to remove that unused table manually if present:

.. code-block:: sql

   DROP TABLE IF EXISTS sender_keys;

Device lifecycle
----------------

When a store has no device row and registration is allowed, the client:

1. generates a Signal identity, signed prekey, Noise keypair and device UUID;
2. registers the device with Facebook using the authenticated session;
3. persists the device and initial keys locally.

When a new device is registered, recent one-to-one conversations are notified
so their clients refresh cached device lists. Reconnects and process restarts
do not send that notification again and never re-register a device.

While running, the device lifecycle publishes prekeys when the server pool is
low, rotates the signed prekey on the long-interval schedule, expires old
prekey generations and handles device-list change notifications from inbound
E2EE frames. These operations update the same SQLite file.

Account binding
---------------

Newly registered devices record the owning account (``fbid``) in device
metadata. Opening a database whose recorded account does not match the
logged-in account is a hard error; use a separate database per account. Legacy
unbound device rows without an account marker are left alone rather than
re-enrolled automatically.

Security and operations
-----------------------

- **Not encrypted at rest.** The SQLite file is plaintext (including private
  keys and session ratchets). Rely on OS account protection and disk/container
  encryption, and never commit or upload the file.
- **Never share or concurrently open a store.** Use one client process per
  database/device. Two live sessions for one account in a process are rejected
  and the server also rejects a second active connection on one device.
- **Back up carefully.** Stop the client (or at minimum checkpoint/close the
  store) before copying the database. If copied live, include the ``-wal`` and
  ``-shm`` sidecars or the copy can be inconsistent. A backup contains secrets
  and must have the same protection as the original.
- **Do not clone a store to make a new device.** Copying the database copies
  the same Signal identity and device registration. To create a distinct
  device, use a different store path and allow registration.
- **Reuse the path.** If the database is deleted or replaced, the old session
  state is gone and the account must enroll a new device. That shows up as a
  new linked device on the account and does not automatically remove old ones.
- **Do not dump contents for debugging.** The file contains key material.
  Listing table names or counts is safe; printing rows is not.

To inspect table names without exposing key material:

.. code-block:: bash

   sqlite3 ~/.local/share/fbchat-muqit/e2ee/1234567890.sqlite ".tables"
