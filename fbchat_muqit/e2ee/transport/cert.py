"""Offline WACert server certificate-chain verification."""
from __future__ import annotations

import hmac
from dataclasses import dataclass

from google.protobuf.message import DecodeError

from fbchat_muqit.e2ee.armadillo.proto.waCert import WACert_pb2
from fbchat_muqit.e2ee.signal import curve

WACERT_ISSUER_SERIAL = 0
WACERT_ROOT_KEY = bytes.fromhex(
    "142375574d0a587166aae71ebe516437c4a28b73e3695c6ce1f7f9545da8ee6b"
)


class CertificateError(ValueError):
    """The encrypted server certificate chain is invalid."""


def _required_bytes(value: bytes, name: str) -> bytes:
    if not value:
        raise CertificateError(f"missing {name}")
    return value


def _parse(data: bytes, name: str):
    if not isinstance(data, bytes):
        raise CertificateError(f"{name} must be bytes")
    message = WACert_pb2.CertChain()
    try:
        message.ParseFromString(data)
    except DecodeError as exc:
        raise CertificateError(f"malformed {name}") from exc
    return message


def _validity(details, now: int, name: str) -> None:
    if not details.HasField("notBefore") or not details.HasField("notAfter"):
        raise CertificateError(f"missing {name} validity")
    # Only now < notBefore and now > notAfter are rejected, so both
    # endpoints are valid.
    if now < details.notBefore:
        raise CertificateError(f"{name} certificate not valid yet")
    if now > details.notAfter:
        raise CertificateError(f"{name} certificate expired")


def verify_server_certificate(
    certificate: bytes,
    server_static_key: bytes,
    *,
    now: int,
) -> None:
    """Verify a serialized ``WACert.CertChain`` against the Noise static key.

    ``details`` are authenticated exactly as serialized inside the outer
    certificate. They are parsed only after their enclosing signature passes.
    ``now`` is an injected Unix timestamp for deterministic validity checks.
    """
    if not isinstance(server_static_key, bytes) or len(server_static_key) != 32:
        raise CertificateError("server static key must be 32 bytes")
    if not isinstance(now, int) or isinstance(now, bool):
        raise CertificateError("now must be an integer Unix timestamp")

    chain = _parse(certificate, "certificate")
    if not chain.HasField("intermediate") or not chain.HasField("leaf"):
        raise CertificateError("missing certificate chain member")
    intermediate = chain.intermediate
    leaf = chain.leaf
    if not intermediate.HasField("details") or not intermediate.HasField("signature"):
        raise CertificateError("missing intermediate certificate part")
    if not leaf.HasField("details") or not leaf.HasField("signature"):
        raise CertificateError("missing leaf certificate part")

    intermediate_raw = intermediate.details
    intermediate_signature = intermediate.signature
    leaf_raw = leaf.details
    leaf_signature = leaf.signature
    if len(intermediate_signature) != 64:
        raise CertificateError("unexpected intermediate signature length")
    if len(leaf_signature) != 64:
        raise CertificateError("unexpected leaf signature length")

    if not curve.verify(WACERT_ROOT_KEY, intermediate_raw, intermediate_signature):
        raise CertificateError("invalid intermediate certificate signature")

    intermediate_details = WACert_pb2.CertChain.NoiseCertificate.Details()
    try:
        intermediate_details.ParseFromString(intermediate_raw)
    except DecodeError as exc:
        raise CertificateError("malformed intermediate certificate details") from exc
    if not intermediate_details.HasField("issuerSerial"):
        raise CertificateError("missing intermediate issuer serial")
    if intermediate_details.issuerSerial != WACERT_ISSUER_SERIAL:
        raise CertificateError("unexpected intermediate issuer serial")
    if not intermediate_details.HasField("serial"):
        raise CertificateError("missing intermediate serial")
    if not intermediate_details.HasField("key") or len(intermediate_details.key) != 32:
        raise CertificateError("invalid intermediate certificate key length")

    if not curve.verify(intermediate_details.key, leaf_raw, leaf_signature):
        raise CertificateError("invalid leaf certificate signature")
    _validity(intermediate_details, now, "intermediate")

    leaf_details = WACert_pb2.CertChain.NoiseCertificate.Details()
    try:
        leaf_details.ParseFromString(leaf_raw)
    except DecodeError as exc:
        raise CertificateError("malformed leaf certificate details") from exc
    if not leaf_details.HasField("issuerSerial"):
        raise CertificateError("missing leaf issuer serial")
    if leaf_details.issuerSerial != intermediate_details.serial:
        raise CertificateError("unexpected leaf issuer serial")
    if not leaf_details.HasField("key"):
        raise CertificateError("missing leaf certificate key")
    if not hmac.compare_digest(leaf_details.key, server_static_key):
        raise CertificateError("certificate key does not match server static key")
    _validity(leaf_details, now, "leaf")


__all__ = [
    "CertificateError",
    "WACERT_ISSUER_SERIAL",
    "WACERT_ROOT_KEY",
    "verify_server_certificate",
]
