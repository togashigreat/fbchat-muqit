"""Offline Messenger ``ClientPayload`` protobuf contract.

This module stops at the plain Messenger protobuf payload.  It does not acquire
CATs, wrap the payload in Armadillo, or perform any transport operation.
"""
from __future__ import annotations

from dataclasses import dataclass


from google.protobuf.unknown_fields import UnknownFieldSet

from .armadillo.proto.waWa6 import WAWebProtobufsWa6_pb2 as wa6


class ClientPayloadError(ValueError):
    """Raised when a Messenger ClientPayload input or wire value is invalid."""


def _uint(value: object, *, name: str, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ClientPayloadError(f"{name} must be an integer")
    if not 0 <= value <= maximum:
        raise ClientPayloadError(f"{name} is outside uint{maximum.bit_length()} range")
    return value


def _username(value: object) -> int:
    if isinstance(value, bool):
        raise ClientPayloadError("facebook user ID must be decimal text or an integer")
    if isinstance(value, int):
        return _uint(value, name="facebook user ID", maximum=2**64 - 1)
    if not isinstance(value, str) or not value or not value.isascii() or not value.isdecimal():
        raise ClientPayloadError("facebook user ID must be decimal text or an integer")
    return _uint(int(value, 10), name="facebook user ID", maximum=2**64 - 1)


def _cat(value: object) -> bytes:
    if not isinstance(value, bytes):
        raise ClientPayloadError("CAT must be bytes")
    return value


def _user_agent(value: object) -> bytes:
    if not isinstance(value, str):
        raise ClientPayloadError("browser user-agent must be a string")
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ClientPayloadError("browser user-agent must be valid UTF-8 text") from exc


def _has(message: object, field: str) -> bool:
    try:
        return message.HasField(field)  # type: ignore[attr-defined]
    except ValueError as exc:
        raise ClientPayloadError(f"field {field} has no presence") from exc


@dataclass(frozen=True)
class ClientPayload:
    """The supported offline Messenger ClientPayload contract.

    ``facebook_user_id`` accepts either a base-10 string or an integer.  The
    other values are copied into the protobuf without any network or crypto
    processing.  ``to_bytes`` returns the complete plain protobuf message.
    """

    facebook_user_id: str | int
    device: int
    cat: bytes
    browser_user_agent: str

    def to_message(self) -> wa6.ClientPayload:
        username = _username(self.facebook_user_id)
        device = _uint(self.device, name="device", maximum=2**32 - 1)
        cat = _cat(self.cat)
        browser_user_agent = _user_agent(self.browser_user_agent)

        user_agent = wa6.ClientPayload.UserAgent()
        user_agent.platform = wa6.ClientPayload.UserAgent.Platform.BLUE_WEB
        user_agent.appVersion.primary = 301
        # Assignment is intentional: proto2 presence distinguishes this zero
        # from an omitted secondary component.
        user_agent.appVersion.secondary = 0
        user_agent.appVersion.tertiary = 2
        user_agent.mcc = "000"
        user_agent.mnc = "000"
        user_agent.osVersion = ""
        user_agent.manufacturer = "Linux"
        user_agent.device = "Chrome"
        user_agent.osBuildNumber = ""
        user_agent.releaseChannel = wa6.ClientPayload.UserAgent.ReleaseChannel.DEBUG
        user_agent.localeLanguageIso6391 = "en"
        user_agent.localeCountryIso31661Alpha2 = "en"

        payload = wa6.ClientPayload()
        payload.username = username
        payload.passive = False
        payload.userAgent.CopyFrom(user_agent)
        payload.connectType = wa6.ClientPayload.ConnectType.WIFI_UNKNOWN
        payload.connectReason = wa6.ClientPayload.ConnectReason.USER_ACTIVATED
        payload.device = device
        payload.product = wa6.ClientPayload.Product.MESSENGER
        payload.fbCat = cat
        payload.fbUserAgent = browser_user_agent
        payload.pull = True
        return payload

    def to_bytes(self) -> bytes:
        return self.to_message().SerializeToString(deterministic=True)

    @classmethod
    def from_message(cls, payload: wa6.ClientPayload) -> "ClientPayload":
        if not isinstance(payload, wa6.ClientPayload):
            raise ClientPayloadError("payload must be a ClientPayload protobuf message")
        raw = payload.SerializeToString(deterministic=True)
        try:
            return cls.from_bytes(raw)
        except ClientPayloadError:
            raise

    @classmethod
    def from_bytes(cls, raw: bytes) -> "ClientPayload":
        if not isinstance(raw, bytes):
            raise ClientPayloadError("wire payload must be bytes")
        payload = wa6.ClientPayload()
        try:
            consumed = payload.ParseFromString(raw)
        except Exception as exc:
            raise ClientPayloadError("malformed ClientPayload protobuf") from exc
        if consumed != len(raw):
            raise ClientPayloadError("malformed ClientPayload protobuf")
        # Deterministic serialization rejects noncanonical encodings, but protobuf
        # preserves canonically positioned unknown fields, so inspect those too.
        if payload.SerializeToString(deterministic=True) != raw:
            raise ClientPayloadError("ClientPayload wire bytes are not canonical")

        required = (
            "username", "passive", "userAgent", "connectType", "connectReason",
            "device", "product", "fbCat", "fbUserAgent", "pull",
        )
        present = {field.name for field, _ in payload.ListFields()}
        if present != set(required):
            raise ClientPayloadError("ClientPayload contains omitted or forbidden fields")
        if any(not _has(payload, field) for field in required):
            raise ClientPayloadError("ClientPayload is missing a required field")
        if UnknownFieldSet(payload):
            raise ClientPayloadError("ClientPayload contains unknown fields")
        if payload.passive is not False or payload.pull is not True:
            raise ClientPayloadError("ClientPayload has invalid boolean values")
        if payload.connectType != wa6.ClientPayload.ConnectType.WIFI_UNKNOWN:
            raise ClientPayloadError("ClientPayload has invalid connect type")
        if payload.connectReason != wa6.ClientPayload.ConnectReason.USER_ACTIVATED:
            raise ClientPayloadError("ClientPayload has invalid connect reason")
        if payload.product != wa6.ClientPayload.Product.MESSENGER:
            raise ClientPayloadError("ClientPayload has invalid product")

        user_agent = payload.userAgent
        expected_fields = {
            "platform", "appVersion", "mcc", "mnc", "osVersion", "manufacturer",
            "device", "osBuildNumber", "releaseChannel", "localeLanguageIso6391",
            "localeCountryIso31661Alpha2",
        }
        present = {field.name for field, _ in user_agent.ListFields()}
        if present != expected_fields:
            raise ClientPayloadError("UserAgent contains omitted or missing fields")
        if UnknownFieldSet(user_agent) or UnknownFieldSet(user_agent.appVersion):
            raise ClientPayloadError("UserAgent contains unknown fields")
        if user_agent.platform != wa6.ClientPayload.UserAgent.Platform.BLUE_WEB:
            raise ClientPayloadError("UserAgent has invalid platform")
        version = user_agent.appVersion
        if not (_has(version, "primary") and _has(version, "secondary") and _has(version, "tertiary")):
            raise ClientPayloadError("UserAgent has incomplete app version")
        if _has(version, "quaternary") or _has(version, "quinary"):
            raise ClientPayloadError("UserAgent contains omitted app version fields")
        if (version.primary, version.secondary, version.tertiary) != (301, 0, 2):
            raise ClientPayloadError("UserAgent has invalid app version")
        if (user_agent.mcc, user_agent.mnc, user_agent.osVersion) != ("000", "000", ""):
            raise ClientPayloadError("UserAgent has invalid network or OS values")
        if (user_agent.manufacturer, user_agent.device) != ("Linux", "Chrome"):
            raise ClientPayloadError("UserAgent has invalid device values")
        if user_agent.osBuildNumber != "":
            raise ClientPayloadError("UserAgent has invalid OS build number")
        if user_agent.releaseChannel != wa6.ClientPayload.UserAgent.ReleaseChannel.DEBUG:
            raise ClientPayloadError("UserAgent has invalid release channel")
        if (user_agent.localeLanguageIso6391, user_agent.localeCountryIso31661Alpha2) != ("en", "en"):
            raise ClientPayloadError("UserAgent has invalid locale")

        try:
            browser_user_agent = payload.fbUserAgent.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ClientPayloadError("fbUserAgent is not valid UTF-8") from exc
        return cls(
            facebook_user_id=str(payload.username),
            device=payload.device,
            cat=bytes(payload.fbCat),
            browser_user_agent=browser_user_agent,
        )


__all__ = ["ClientPayload", "ClientPayloadError"]
