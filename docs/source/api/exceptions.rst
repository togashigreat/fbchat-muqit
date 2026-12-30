Exceptions
==========

Public exception hierarchy
--------------------------

.. autoclass:: fbchat_muqit.FBChatError
   :members:
   :show-inheritance:

.. autoclass:: fbchat_muqit.MessageNotSentError
   :show-inheritance:

.. autoclass:: fbchat_muqit.MessageDeliveryUnknownError
   :show-inheritance:

.. autoclass:: fbchat_muqit.E2EEError
   :show-inheritance:

.. autoclass:: fbchat_muqit.E2EEAlreadyRunningError
   :show-inheritance:

.. autoclass:: fbchat_muqit.E2EERegistrationError
   :show-inheritance:

.. autoclass:: fbchat_muqit.exception.errors.E2EEThreadSettingsUnavailable
   :show-inheritance:

Additional exception classes
----------------------------

The full hierarchy lives in ``fbchat_muqit.exception.errors`` and can be
imported directly when handling specific failures. Common subclasses include:

.. list-table::
   :header-rows: 1

   * - Exception
     - Meaning
   * - ``AuthenticationError`` / ``LoginError``
     - Missing, invalid or unauthenticated client state.
   * - ``SessionExpiredError``
     - The authenticated session is no longer valid; export fresh cookies.
   * - ``APIError`` / ``FacebookAPIError`` / ``ResponseError``
     - Facebook/GraphQL request or response failure.
   * - ``RateLimitError`` / ``NetworkError``
     - Transport-level throttling or network failure.
   * - ``ValidationError``
     - Invalid argument combination before any network write.
   * - ``MessageSendError`` / ``AttachmentError``
     - Send or attachment failure; ``MessageNotSentError`` and
       ``MessageDeliveryUnknownError`` specialize send outcomes.
   * - ``ThreadError`` / ``E2EEThreadSettingsUnavailable``
     - Thread operation failure; encrypted settings readback is unavailable.
   * - ``RealtimeError`` / ``ConnectionError``
     - Live transport connection or lifecycle failure.
   * - ``SchemaTooNewError`` (``fbchat_muqit.e2ee.store``)
     - The E2EE SQLite store was written by a newer schema version.
   * - ``E2EEAlreadyRunningError`` / ``E2EERegistrationError``
     - Encrypted session exclusivity or first-run registration failure.

Use ``MessageNotSentError`` when nothing was submitted (safe to fix inputs and
retry deliberately) and ``MessageDeliveryUnknownError`` when the outcome is
ambiguous (do not blindly replay; reconcile using ``message_id`` when known).
