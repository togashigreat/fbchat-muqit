"""Evidence-backed, injected CAT acquisition boundary.

This module parses the CAT response returned by the reference MAWCatQuery
operation. It owns neither HTTP sessions nor CAT refresh/lifecycle policy.
"""
from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from .cat import OpaqueCAT


MAW_CAT_QUERY = "MAWCatQuery"
MAW_CAT_QUERY_DOC_ID = "29559957360285299"


class CATBootstrapError(Exception):
    """Base CAT/bootstrap error."""


class CATRequestError(CATBootstrapError):
    """The injected authenticated request failed."""


class CATResponseError(CATBootstrapError):
    """The CAT response is malformed or missing required data."""


@dataclass(frozen=True, slots=True)
class CATBootstrapResult:
    cat: OpaqueCAT
    expiration_time_in_seconds: int


CATRequest = Callable[[str, Mapping[str, Any]], Awaitable[Any] | Any]


def parse_cat_response(payload: str | bytes | Mapping[str, Any]) -> CATBootstrapResult:
    """Parse the exact reference ``MAWCatQuery`` response shape."""
    try:
        value: Any = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as exc:
        raise CATResponseError("malformed CAT response JSON") from exc
    if not isinstance(value, Mapping):
        raise CATResponseError("CAT response must be an object")
    data = value.get("data")
    if not isinstance(data, Mapping):
        raise CATResponseError("CAT response is missing data")
    result = data.get("secure_message_over_wa_cat_query")
    if not isinstance(result, Mapping):
        raise CATResponseError("CAT response is missing secure_message_over_wa_cat_query")
    token = result.get("encrypted_serialized_cat")
    expiry = result.get("expiration_time_in_seconds")
    if type(token) is not str or not token:
        raise CATResponseError("CAT response has no non-empty encrypted_serialized_cat")
    if type(expiry) is not int:
        raise CATResponseError("CAT response expiry must be an integer")
    return CATBootstrapResult(OpaqueCAT(token), expiry)


async def acquire_cat(request: CATRequest) -> CATBootstrapResult:
    """Acquire one CAT through an injected authenticated request seam.

    The caller owns authentication and sends the established direct form shape
    through ``State._post``. This function owns no HTTP/session or refresh policy.
    """
    try:
        response = request(MAW_CAT_QUERY, {})
        if inspect.isawaitable(response):
            response = await response
    except Exception as exc:
        raise CATRequestError("MAWCatQuery request failed") from exc
    try:
        return parse_cat_response(response)
    except CATBootstrapError:
        raise
    except Exception as exc:
        raise CATResponseError("failed to parse CAT response") from exc


async def acquire_cat_from_state(state: Any) -> CATBootstrapResult:
    """Issue the direct MAWCatQuery form through an existing authenticated State."""
    async def request(operation: str, variables: Mapping[str, Any]) -> Any:
        if operation != MAW_CAT_QUERY or variables != {}:
            raise CATRequestError("unexpected CAT request shape")
        return await state._post(
            "/api/graphql/",
            data={
                "fb_api_caller_class": "RelayModern",
                "fb_api_req_friendly_name": MAW_CAT_QUERY,
                "variables": variables,
                "server_timestamps": True,
                "doc_id": MAW_CAT_QUERY_DOC_ID,
            },
            raw=True,
        )
    return await acquire_cat(request)


__all__ = [
    "MAW_CAT_QUERY", "MAW_CAT_QUERY_DOC_ID", "CATBootstrapError",
    "CATRequestError", "CATResponseError", "CATBootstrapResult",
    "parse_cat_response", "acquire_cat",
]
