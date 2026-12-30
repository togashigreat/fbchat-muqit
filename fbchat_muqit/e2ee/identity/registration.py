"""Pure offline builders and strict parsers for ICDC registration forms."""

from __future__ import annotations

import base64
import json
import struct
import uuid as uuidlib
from dataclasses import dataclass
from typing import Any, Mapping

from ..signal import curve
from ..store.records import DeviceRecord
from .cat import CAT
from .icdc import ICDCBundle, ICDCError, calculate_ihash

MAX_REGISTRATION_ID = 16_380
_UINT32_MAX = 2**32 - 1


class RegistrationError(ValueError):
    """Invalid offline registration field or synthetic response."""


def _decimal(value: int, field: str, *, minimum: int = 0, maximum: int | None = None) -> str:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bound = f" in {minimum}..{maximum}" if maximum is not None else f" >= {minimum}"
        raise RegistrationError(f"{field} must be an integer{bound}")
    return str(value)


def _cat_text(cat: CAT | str) -> str:
    if isinstance(cat, str):
        token = cat
    else:
        try:
            token = cat.token
        except AttributeError as exc:
            raise RegistrationError("CAT must expose opaque token text") from exc
    if not isinstance(token, str) or not token:
        raise RegistrationError("CAT token must be non-empty text")
    return token


def _uuid_text(device_id: uuidlib.UUID | str) -> str:
    try:
        return str(device_id if isinstance(device_id, uuidlib.UUID) else uuidlib.UUID(str(device_id)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise RegistrationError("device_id must be a UUID") from exc


def _standard_b64(value: bytes, field: str) -> str:
    return base64.b64encode(_bytes(value, field)).decode("ascii")


def _bytes(value: bytes, field: str) -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise RegistrationError(f"{field} must be bytes")
    return bytes(value)


def _fixed_bytes(value: bytes, field: str, length: int) -> bytes:
    value = _bytes(value, field)
    if len(value) != length:
        raise RegistrationError(f"{field} must be {length} bytes")
    return value


def build_icdc_fetch_form(
    *, fbid: int, cat: CAT | str, app_id: int, device_id: uuidlib.UUID | str
) -> dict[str, str]:
    """Build a fresh ``fb_icdc_fetch`` form mapping without making a request."""
    return {
        "fbid": _decimal(fbid, "fbid", maximum=2**63 - 1),
        "fb_cat": _cat_text(cat),
        "app_id": _decimal(app_id, "app_id", maximum=2**63 - 1),
        "device_id": _uuid_text(device_id),
    }


def build_register_form(
    *,
    fbid: int,
    cat: CAT | str,
    app_id: int,
    device_id: uuidlib.UUID | str,
    device: DeviceRecord,
    icdc: ICDCBundle,
) -> dict[str, str]:
    """Build the exact standard-Base64 ``fb_register_v2`` form.

    The caller supplies an already-built/signed ICDC fixture.  CAT is treated
    as opaque text and no HTTP operation is performed.
    """
    # Accept either the generated domain object or its persistence record;
    # callers can choose whether the registration boundary sees metadata.
    record = getattr(device, "record", device)
    registration_id = _decimal(
        record.registration_id,
        "registration_id",
        minimum=1,
        maximum=MAX_REGISTRATION_ID,
    )
    signed_prekey_id = record.signed_prekey_id
    if type(signed_prekey_id) is not int or not 0 <= signed_prekey_id <= _UINT32_MAX:
        raise RegistrationError("signed_prekey_id must fit uint32")
    identity_public = _fixed_bytes(
        record.identity_public_key, "identity_public_key", curve.KEY_SIZE + 1
    )
    if identity_public[0] != curve.DJB_TYPE:
        raise RegistrationError("identity_public_key must be 0x05-prefixed")
    signed_public = _fixed_bytes(
        record.signed_prekey_public_key, "signed_prekey_public_key", curve.KEY_SIZE + 1
    )
    if signed_public[0] != curve.DJB_TYPE:
        raise RegistrationError("signed_prekey_public_key must be 0x05-prefixed")
    signature = _fixed_bytes(
        record.signed_prekey_signature, "signed_prekey_signature", curve.SIGNATURE_SIZE
    )
    identities = tuple(_fixed_bytes(identity, "ICDC identity", curve.KEY_SIZE) for identity in icdc.identities)
    if not identities:
        raise RegistrationError("ICDC identity list must not be empty")
    if tuple(identities) != icdc.identities:
        raise RegistrationError("ICDC identities are malformed")
    try:
        ihash = calculate_ihash(identities)
    except ICDCError as exc:
        raise RegistrationError(str(exc)) from exc
    return {
        "fbid": _decimal(fbid, "fbid", maximum=2**63 - 1),
        "fb_cat": _cat_text(cat),
        "app_id": _decimal(app_id, "app_id", maximum=2**63 - 1),
        "device_id": _uuid_text(device_id),
        "e_regid": _standard_b64(struct.pack(">I", int(registration_id)), "e_regid"),
        "e_keytype": _standard_b64(bytes([curve.DJB_TYPE]), "e_keytype"),
        "e_ident": _standard_b64(identity_public[1:], "e_ident"),
        "e_skey_id": _standard_b64(struct.pack(">I", signed_prekey_id)[1:], "e_skey_id"),
        "e_skey_val": _standard_b64(signed_public[1:], "e_skey_val"),
        "e_skey_sig": _standard_b64(signature, "e_skey_sig"),
        "icdc_list": _standard_b64(icdc.serialized, "icdc_list"),
        "icdc_ts": _decimal(icdc.timestamp, "icdc.timestamp", minimum=-(2**63), maximum=2**63 - 1),
        "icdc_seq": _decimal(icdc.sequence, "icdc.sequence", maximum=2**31 - 1),
        "ihash": _standard_b64(ihash, "ihash"),
    }


@dataclass(frozen=True, slots=True)
class ICDCFetchResponse:
    device_identities: tuple[str, ...]
    icdc_seq: int
    status: int


@dataclass(frozen=True, slots=True)
class ICDCRegisterResponse:
    icdc_success: bool | None
    product: str
    status: int
    type: str
    wa_device_id: int


def _json_object(payload: str | bytes | bytearray) -> Mapping[str, Any]:
    try:
        value = json.loads(payload)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as exc:
        raise RegistrationError("malformed JSON response") from exc
    if not isinstance(value, dict):
        raise RegistrationError("response must be a JSON object")
    return value


def _required(data: Mapping[str, Any], name: str, expected: type) -> Any:
    if name not in data:
        raise RegistrationError(f"response missing {name}")
    value = data[name]
    if type(value) is not expected:
        raise RegistrationError(f"response field {name} has wrong type")
    return value


def parse_icdc_fetch_response(payload: str | bytes | bytearray) -> ICDCFetchResponse:
    """Strictly parse a synthetic ``fb_icdc_fetch`` JSON response."""
    data = _json_object(payload)
    identities = _required(data, "device_identities", list)
    if any(type(identity) is not str for identity in identities):
        raise RegistrationError("device_identities must contain only strings")
    # Decode now so malformed Base64 and wrong identity lengths fail at the
    # response boundary rather than later during registration construction.
    from .icdc import parse_device_identities

    try:
        parse_device_identities(identities)
    except ICDCError as exc:
        raise RegistrationError(str(exc)) from exc
    sequence = _required(data, "icdc_seq", int)
    status = _required(data, "status", int)
    if sequence < 0 or sequence > 2**31 - 1:
        raise RegistrationError("icdc_seq is outside int32 range")
    return ICDCFetchResponse(tuple(identities), sequence, status)


def parse_register_response(payload: str | bytes | bytearray) -> ICDCRegisterResponse:
    """Strictly parse a synthetic registration result.

    Facebook can return HTTP success with an inner non-200 status; that is a
    failed registration and is rejected here.
    """
    data = _json_object(payload)
    icdc_success = None if "icdc_success" not in data else _required(data, "icdc_success", bool)
    result = ICDCRegisterResponse(
        icdc_success=icdc_success,
        product=_required(data, "product", str),
        status=_required(data, "status", int),
        type=_required(data, "type", str),
        wa_device_id=_required(data, "wa_device_id", int),
    )
    if result.status != 200:
        raise RegistrationError(f"registration response status is {result.status}, want 200")
    if result.wa_device_id < 0:
        raise RegistrationError("wa_device_id must be non-negative")
    return result


# Reference-oriented aliases.
build_fetch_form = build_icdc_fetch_form
build_registration_form = build_register_form
parse_fetch_response = parse_icdc_fetch_response
parse_registration_response = parse_register_response

__all__ = [
    "ICDCFetchResponse",
    "ICDCRegisterResponse",
    "RegistrationError",
    "build_fetch_form",
    "build_icdc_fetch_form",
    "build_register_form",
    "build_registration_form",
    "parse_fetch_response",
    "parse_icdc_fetch_response",
    "parse_register_response",
    "parse_registration_response",
]
