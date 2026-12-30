"""Offline Messenger prekey protocol and local lifecycle.

Nothing in this package performs network I/O.  The request builders mirror the
WhatsApp `encrypt` IQs; that makes them reference-compatible, **not**
Messenger-confirmed.
"""
from .errors import PreKeyError, PreKeyRequestError, PreKeyResponseError
from .lifecycle import PreKeyLifecycleError, PreKeyManager, Reservation
from .model import PreKeyFailure, PreKeyResult, PreKeySuccess
from .protocol import (
    MAX_PREKEY_ID,
    MESSENGER_SERVER,
    PREKEY_NAMESPACE,
    REFERENCE_SERVER_JID,
    WIRE_PREKEY_ID_SIZE,
    WIRE_PUBLIC_KEY_SIZE,
    WIRE_REGISTRATION_ID_SIZE,
    WIRE_SIGNATURE_SIZE,
    build_encrypt_prekey_request,
    build_prekey_count_request,
    build_prekey_request,
    build_prekey_upload_request,
    parse_prekey_count,
    parse_prekey_response,
    parse_prekey_result,
    retrieve_prekeys,
    validate_prekey_upload_response,
)
from .retrieval import (
    DEFAULT_RETRIEVAL_TIMEOUT,
    bundles_by_address,
    new_retrieval_iq_id,
    retrieve_device_bundles,
)

__all__ = [
    "DEFAULT_RETRIEVAL_TIMEOUT",
    "MESSENGER_SERVER",
    "MAX_PREKEY_ID",
    "PREKEY_NAMESPACE",
    "PreKeyError",
    "PreKeyFailure",
    "PreKeyLifecycleError",
    "PreKeyManager",
    "PreKeyRequestError",
    "PreKeyResponseError",
    "PreKeyResult",
    "PreKeySuccess",
    "REFERENCE_SERVER_JID",
    "Reservation",
    "WIRE_PREKEY_ID_SIZE",
    "WIRE_PUBLIC_KEY_SIZE",
    "WIRE_REGISTRATION_ID_SIZE",
    "WIRE_SIGNATURE_SIZE",
    "build_encrypt_prekey_request",
    "build_prekey_count_request",
    "build_prekey_request",
    "build_prekey_upload_request",
    "bundles_by_address",
    "new_retrieval_iq_id",
    "parse_prekey_count",
    "parse_prekey_response",
    "parse_prekey_result",
    "retrieve_device_bundles",
    "retrieve_prekeys",
    "validate_prekey_upload_response",
]
