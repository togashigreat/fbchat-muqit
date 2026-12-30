"""Offline-testable orchestration for E2EE device registration.

This module owns sequencing and validation around the existing identity
builders.  It does not create an HTTP client or session.  Callers provide an
already-authenticated request seam; production callers may adapt State._post,
while deterministic tests use an in-memory callable.

The final registration request is deliberately an explicit method call.  CAT,
registration forms, cookies, and response bodies are never logged by this
module in their raw form.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import uuid as uuidlib
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Awaitable, Callable, Mapping

from ..store.records import DeviceRecord
from .cat import CAT
from .icdc import build_icdc_from_encoded
from .registration import (
    ICDCFetchResponse,
    ICDCRegisterResponse,
    RegistrationError,
    build_icdc_fetch_form,
    build_register_form,
    parse_icdc_fetch_response,
    parse_register_response,
)

ICDC_FETCH_URL = "https://reg-e2ee.facebook.com/v2/fb_icdc_fetch"
ICDC_REGISTER_URL = "https://reg-e2ee.facebook.com/v2/fb_register_v2"

_SENSITIVE_FORM_FIELDS = frozenset({
    "fb_cat", "e_regid", "e_keytype", "e_ident", "e_skey_id",
    "e_skey_val", "e_skey_sig", "icdc_list", "icdc_ts", "icdc_seq", "ihash",
})


class LiveRegistrationError(Exception):
    """Base error for the offline-testable registration orchestration."""


class RegistrationRequestError(LiveRegistrationError):
    """The injected authenticated request failed or returned an invalid result."""


class RegistrationPreflightError(RegistrationRequestError):
    """A request was rejected locally before the session was touched."""


class RegistrationHTTPError(LiveRegistrationError):
    """The endpoint returned a non-success HTTP status."""


class RegistrationResponseError(LiveRegistrationError):
    """An endpoint response was malformed or failed its protocol parser."""


class RegistrationPersistenceError(LiveRegistrationError):
    """Remote registration succeeded but local persistence failed."""


class RegistrationState(str, Enum):
    GENERATED = "generated"
    PREPARED = "prepared"
    REMOTE_REGISTERED = "remote_registered"
    LOCALLY_PERSISTED = "locally_persisted"
    REMOTE_RESULT_UNKNOWN = "remote_result_unknown"
    LOCAL_PERSISTENCE_FAILED = "local_persistence_failed"


@dataclass(frozen=True, slots=True)
class RegistrationHTTPResponse:
    """The minimum response contract required by the registration boundary.

    ``status_code`` is intentionally required rather than inferred from raw
    bytes.  An adapter around State._post(raw=True) must obtain or preserve
    this value before calling the orchestrator; raw bytes alone are not proof
    of HTTP success.
    """

    status_code: int
    body: str | bytes | bytearray | Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class PreparedRegistration:
    """All deterministic output prepared before the mutating request."""

    device: DeviceRecord
    device_uuid: str
    cat: CAT
    fetch: ICDCFetchResponse
    icdc: Any
    fetch_form: dict[str, str]
    register_form: dict[str, str]


@dataclass(frozen=True, slots=True)
class RegistrationOutcome:
    """Immutable lifecycle result; no raw protocol or credential data."""

    state: RegistrationState
    response: ICDCRegisterResponse | None = None
    device: DeviceRecord | None = None
    wa_device_id: int | None = None
    error: BaseException | None = None


# Backward-compatible success result name for callers that only need the
# validated response and persisted device.
RegistrationResult = RegistrationOutcome


Request = Callable[
    [str, Mapping[str, str], Mapping[str, str]],
    Awaitable[RegistrationHTTPResponse] | RegistrationHTTPResponse,
]
Logger = Callable[[str, Mapping[str, Any]], Any]
Diagnostics = Callable[[Mapping[str, Any]], Any]


class StateICDCFetchTransport:
    """Single-request adapter over an authenticated ``State._session``.

    The adapter exposes only the non-mutating ``fb_icdc_fetch`` operation.  It
    never calls ``State._post``: that path loses HTTP status in raw mode and
    logs ``fb_cat``.  The supplied session remains the CookieJar owner.
    """

    def __init__(self, state: Any, *, diagnostics: Diagnostics | None = None) -> None:
        session = getattr(state, "_session", None)
        if session is None or not hasattr(session, "post"):
            raise TypeError("state must provide an authenticated _session")
        self._session = session
        self._diagnostics = diagnostics

    async def __call__(
        self,
        url: str,
        form: Mapping[str, str],
        headers: Mapping[str, str],
    ) -> RegistrationHTTPResponse:
        if url != ICDC_FETCH_URL:
            raise RegistrationPreflightError("transport only supports fb_icdc_fetch")
        if any(key.lower() == "cookie" for key in headers):
            raise RegistrationPreflightError("transport does not accept a manual Cookie header")
        request_data = dict(form)
        request_headers = dict(headers)
        if self._diagnostics is not None:
            self._diagnostics({
                "method": "POST",
                "url": ICDC_FETCH_URL,
                "field_names": tuple(sorted(request_data)),
                "header_names": tuple(sorted(request_headers)),
            })
        try:
            async with self._session.post(
                ICDC_FETCH_URL, data=request_data, headers=request_headers
            ) as response:
                body = await response.read()
                status = response.status
        except Exception as exc:
            raise RegistrationRequestError("ICDC fetch transport failed") from exc
        if not isinstance(status, int) or isinstance(status, bool):
            raise RegistrationRequestError("response status must be an integer")
        # Return status-bearing bytes for both success and HTTP failure; the
        # orchestration boundary decides how to parse or reject the response.
        return RegistrationHTTPResponse(status, body)


class StateICDCRegisterTransport:
    """Single-request adapter for an explicitly authorized registration POST.

    This seam returns the raw status and body without parsing or persistence.
    The caller owns the decision to inspect the response or cross the existing
    ``LiveDeviceRegistrar.register`` mutation boundary later.
    """

    def __init__(self, state: Any, *, diagnostics: Diagnostics | None = None) -> None:
        session = getattr(state, "_session", None)
        if session is None or not hasattr(session, "post"):
            raise TypeError("state must provide an authenticated _session")
        self._session = session
        self._diagnostics = diagnostics

    async def __call__(
        self,
        url: str,
        form: Mapping[str, str],
        headers: Mapping[str, str],
    ) -> RegistrationHTTPResponse:
        if url != ICDC_REGISTER_URL:
            raise RegistrationPreflightError("transport only supports fb_register_v2")
        if any(key.lower() == "cookie" for key in headers):
            raise RegistrationPreflightError("transport does not accept a manual Cookie header")
        request_data = dict(form)
        request_headers = dict(headers)
        if self._diagnostics is not None:
            self._diagnostics({
                "method": "POST",
                "url": ICDC_REGISTER_URL,
                "field_names": tuple(sorted(request_data)),
                "header_names": tuple(sorted(request_headers)),
            })
        try:
            async with self._session.post(
                ICDC_REGISTER_URL, data=request_data, headers=request_headers
            ) as response:
                body = await response.read()
                status = response.status
        except Exception as exc:
            raise RegistrationRequestError("ICDC registration transport failed") from exc
        if not isinstance(status, int) or isinstance(status, bool):
            raise RegistrationRequestError("response status must be an integer")
        return RegistrationHTTPResponse(status, body)


def build_registration_headers(
    *,
    facebook_origin: str = "https://www.facebook.com",
    messages_url: str = "https://www.facebook.com/messages",
) -> dict[str, str]:
    """Build the narrow reference-shaped headers for either registration POST.

    Cookies are intentionally absent: the authenticated session/request adapter
    owns cookie selection and must not be replaced or copied here.
    """
    return {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Accept-Language": "en-US,en;q=0.9",
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "cross-site",
        "Origin": facebook_origin,
        "Referer": messages_url.rstrip("/") + "/",
    }


def redact_form(form: Mapping[str, str]) -> dict[str, str]:
    """Return a safe-to-log form summary without registration secrets."""
    return {
        str(key): "<redacted>" if key in _SENSITIVE_FORM_FIELDS else str(value)
        for key, value in form.items()
    }


async def _call_request(
    request: Request,
    url: str,
    form: Mapping[str, str],
    headers: Mapping[str, str],
    *,
    logger: Logger | None,
) -> RegistrationHTTPResponse:
    # Never pass a canonical builder mapping to a State adapter: State._post
    # mutates its data argument with State-specific request parameters.
    request_data = dict(form)
    request_headers = dict(headers)
    if logger is not None:
        logger(url, {"data": redact_form(request_data), "headers": dict(request_headers)})
    try:
        response = request(url, request_data, request_headers)
        if inspect.isawaitable(response):
            response = await response
    except RegistrationPreflightError:
        raise
    except Exception as exc:
        raise RegistrationRequestError(f"request failed for {url}") from exc
    if not isinstance(response, RegistrationHTTPResponse):
        raise RegistrationRequestError("request seam returned an invalid response")
    if not isinstance(response.status_code, int) or isinstance(response.status_code, bool):
        raise RegistrationRequestError("response status_code must be an integer")
    if not 200 <= response.status_code < 300:
        raise RegistrationHTTPError(
            f"registration endpoint returned HTTP {response.status_code}"
        )
    return response


def _parse_fetch(response: RegistrationHTTPResponse) -> ICDCFetchResponse:
    try:
        return parse_icdc_fetch_response(response.body)  # type: ignore[arg-type]
    except (RegistrationError, TypeError, ValueError) as exc:
        raise RegistrationResponseError("malformed ICDC fetch response") from exc


def _parse_register(response: RegistrationHTTPResponse) -> ICDCRegisterResponse:
    try:
        return parse_register_response(response.body)  # type: ignore[arg-type]
    except (RegistrationError, TypeError, ValueError) as exc:
        raise RegistrationResponseError("malformed ICDC registration response") from exc


class LiveDeviceRegistrar:
    """Prepare and explicitly submit one E2EE device registration.

    Construction has no side effects.  ``prepare`` performs only the
    non-mutating ICDC fetch and local deterministic construction.  ``register``
    is the sole method that invokes ``fb_register_v2`` and it never retries.
    """

    def __init__(
        self,
        request: Request,
        *,
        fbid: int,
        app_id: int,
        device_uuid: uuidlib.UUID | str,
        cat: CAT,
        timestamp: int,
        headers: Mapping[str, str] | None = None,
        logger: Logger | None = None,
    ) -> None:
        self._request = request
        self.fbid = fbid
        self.app_id = app_id
        self.device_uuid = str(device_uuid if isinstance(device_uuid, uuidlib.UUID) else uuidlib.UUID(str(device_uuid)))
        self.cat = cat
        self.timestamp = timestamp
        self.headers = dict(headers or build_registration_headers())
        self.logger = logger
        self._registration_lock = asyncio.Lock()

    async def prepare(self, device: DeviceRecord) -> PreparedRegistration:
        """Fetch ICDC metadata and prepare both canonical forms, without mutation."""
        fetch_form = build_icdc_fetch_form(
            fbid=self.fbid,
            cat=self.cat,
            app_id=self.app_id,
            device_id=self.device_uuid,
        )
        fetch_response = await _call_request(
            self._request, ICDC_FETCH_URL, fetch_form, self.headers, logger=self.logger
        )
        fetched = _parse_fetch(fetch_response)
        if fetched.status != 200:
            raise RegistrationResponseError(
                f"ICDC fetch response status is {fetched.status}, want 200"
            )
        try:
            icdc = build_icdc_from_encoded(
                fetched.device_identities,
                device.identity_public_key[1:],
                icdc_seq=fetched.icdc_seq,
                timestamp=self.timestamp,
                identity_private_key=device.identity_private_key,
            )
            register_form = build_register_form(
                fbid=self.fbid,
                cat=self.cat,
                app_id=self.app_id,
                device_id=self.device_uuid,
                device=device,
                icdc=icdc,
            )
        except Exception as exc:
            raise RegistrationResponseError(
                "failed to construct deterministic registration material"
            ) from exc
        return PreparedRegistration(
            device=device,
            device_uuid=self.device_uuid,
            cat=self.cat,
            fetch=fetched,
            icdc=icdc,
            fetch_form=dict(fetch_form),
            register_form=dict(register_form),
        )

    async def register(self, prepared: PreparedRegistration, keystore: Any) -> RegistrationOutcome:
        """Perform one registration POST and classify the local lifecycle outcome.

        The lock serializes concurrent calls through this registrar instance;
        it does not suppress duplicate requests or provide idempotency.
        """
        async with self._registration_lock:
            try:
                response = await _call_request(
                    self._request,
                    ICDC_REGISTER_URL,
                    prepared.register_form,
                    self.headers,
                    logger=self.logger,
                )
            except (RegistrationHTTPError, RegistrationPreflightError) as exc:
                return RegistrationOutcome(RegistrationState.PREPARED, error=exc)
            except RegistrationRequestError as exc:
                return RegistrationOutcome(
                    RegistrationState.REMOTE_RESULT_UNKNOWN, error=exc
                )

            try:
                parsed = _parse_register(response)
            except RegistrationResponseError as exc:
                try:
                    body = response.body
                    decoded = json.loads(body) if not isinstance(body, Mapping) else body
                    inner_status = decoded.get("status") if isinstance(decoded, Mapping) else None
                except (TypeError, ValueError, UnicodeDecodeError, AttributeError):
                    inner_status = None
                if type(inner_status) is int and inner_status != 200:
                    return RegistrationOutcome(RegistrationState.PREPARED, error=exc)
                return RegistrationOutcome(
                    RegistrationState.REMOTE_RESULT_UNKNOWN, error=exc
                )

            updated = replace(prepared.device, device_id=parsed.wa_device_id)
            try:
                await keystore.save_device(updated)
            except Exception as exc:
                persistence_error = RegistrationPersistenceError(
                    "registration succeeded but local device persistence failed"
                )
                persistence_error.__cause__ = exc
                return RegistrationOutcome(
                    RegistrationState.LOCAL_PERSISTENCE_FAILED,
                    response=parsed,
                    device=updated,
                    wa_device_id=parsed.wa_device_id,
                    error=persistence_error,
                )
            return RegistrationOutcome(
                RegistrationState.LOCALLY_PERSISTED,
                response=parsed,
                device=updated,
                wa_device_id=parsed.wa_device_id,
            )


__all__ = [
    "ICDC_FETCH_URL",
    "ICDC_REGISTER_URL",
    "LiveDeviceRegistrar",
    "StateICDCFetchTransport",
    "StateICDCRegisterTransport",
    "LiveRegistrationError",
    "PreparedRegistration",
    "RegistrationHTTPError",
    "RegistrationHTTPResponse",
    "RegistrationOutcome",
    "RegistrationPersistenceError",
    "RegistrationPreflightError",
    "RegistrationRequestError",
    "RegistrationState",
    "RegistrationResponseError",
    "RegistrationResult",
    "build_registration_headers",
    "redact_form",
]
