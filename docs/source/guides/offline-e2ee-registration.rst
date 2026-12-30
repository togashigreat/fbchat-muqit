E2EE identity and registration internals
========================================

This page documents the internal device-registration building blocks under
``fbchat_muqit.e2ee.identity``. The live client uses these builders when the
device store is empty and registration is allowed (``e2ee=True`` or an
``E2EESessionConfig`` with registration enabled). Applications normally do not
call these modules directly — see :doc:`e2ee-device-store`.

Scope
-----

The builders and parsers in ``registration.py`` and ``icdc.py`` are pure
functions: they do not perform HTTP requests or read cookies by themselves.
``live_registration.py`` combines them with the authenticated ``State``
session to fetch/update the ICDC list, submit registration, and persist the
device row. ``CAT`` is an opaque protocol token whose text is redacted from
``OpaqueCAT.__repr__``. Deterministic offline tests can exercise the pure
functions with synthetic inputs without any network access.

Device model
------------

``generate_device`` creates a ``DeviceRecord`` containing:

* a registration ID in the inclusive range ``1..16380``;
* a clamped 32-byte Curve25519 identity private key and a 33-byte
  ``0x05 || raw_public`` Signal public key;
* a signed prekey and a 64-byte XEdDSA signature over its 33-byte serialized
  public key;
* a raw 32-byte Curve25519 Noise private/public keypair;
* a deterministic-in-tests UUID, retained in opaque ``facebook_uuid`` and
  ``device_uuid`` metadata entries.

Noise keys are persisted as nullable columns (introduced in schema version 2
and retained in the current schema version 5). The nullable migration
preserves schema-version-1 rows and does not synthesize or replace their key
material.  A newly saved device must have a complete Noise
pair.  A legacy row can therefore be loaded for migration inspection, but
cannot be saved again until its keypair is explicitly supplied.

ICDC protobuf and signing
-------------------------

The checked-in proto2 schema is ``identity/proto/wa_armadillo_icdc.proto``:

.. code-block:: protobuf

   message ICDCIdentityList {
       optional int32 seq = 1;
       optional int64 timestamp = 2;
       repeated bytes devices = 3;
       optional int32 signingDeviceIndex = 4;
   }

   message SignedICDCIdentityList {
       optional bytes details = 1;
       optional bytes signature = 2;
   }

Fetched identities are decoded from canonical, unpadded raw URL-safe
Base64 and must each decode to exactly 32 bytes.  Their order is retained in
the signed ``devices`` list.  The local identity is appended only when it is
absent; only that append increments the supplied sequence.  The signing index
is the identity's position in this unsorted list.  The unsigned details bytes
are serialized deterministically and signed with the local Curve25519 identity
key.  The wrapper contains those exact details bytes and the 64-byte signature.

Registration form encodings
---------------------------

``build_icdc_fetch_form`` returns a fresh mapping containing decimal ``fbid``
and ``app_id``, opaque ``fb_cat``, and the canonical UUID string ``device_id``.

``build_register_form`` returns these exact ``fb_register_v2`` fields:

* ``e_regid``: standard Base64 of a big-endian uint32 registration ID;
* ``e_keytype``: standard Base64 of the single byte ``0x05``;
* ``e_ident`` and ``e_skey_val``: standard Base64 of the raw 32-byte public
  values (the Signal ``0x05`` prefix is not included);
* ``e_skey_id``: standard Base64 of exactly the final three bytes of a
  big-endian uint32 signed-prekey ID;
* ``e_skey_sig``: standard Base64 of the 64-byte signed-prekey signature;
* ``icdc_list``: standard Base64 of the serialized signed ICDC wrapper;
* ``icdc_ts`` and ``icdc_seq``: decimal timestamp and sequence values;
* ``ihash``: standard Base64 of the first ten SHA-256 bytes over the
  lexicographically sorted raw ICDC identities.

The builders only return data.  They do not submit it.

Synthetic response parsers
---------------------------

``parse_icdc_fetch_response`` requires JSON fields ``device_identities``
(list of valid encoded identities), ``icdc_seq`` (int32), and ``status``.
``parse_register_response`` requires ``icdc_success`` (bool), ``product``
(string), ``status`` (integer), ``type`` (string), and ``wa_device_id``
(non-negative integer).  A registration response with an inner status other
than 200 is rejected even if an outer HTTP layer would have reported success.
No response parser opens a socket.

Wire-behaviour notes
--------------------

The field names, decimal values, Base64 boundaries, three-byte ID encoding,
identity append/index behavior, and ``ihash`` calculation follow the observed
registration protocol. Deterministic Python tests cover protobuf serialization,
signatures, tamper and wrong-key rejection, migration, form fields, boundary
IDs, and malformed responses. A re-registration increments ``icdc_seq`` only
when appending a missing local identity; the offline implementation follows
that observed behavior.

Normal usage does not interact with these internals: configure
:class:`~fbchat_muqit.E2EESessionConfig` or ``Client(..., e2ee=True)`` and let
the client perform first-run registration and persist the result in the
:doc:`e2ee-device-store`.
