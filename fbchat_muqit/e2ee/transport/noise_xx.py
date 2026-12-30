"""Minimal offline Noise XX message flow used by deterministic tests.

This deliberately stops at the authenticated finish boundary. Certificate
parsing/verification is injected as a callback so this module does not make
certificate or account-policy decisions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fbchat_muqit.e2ee.signal import curve

from .cert import verify_server_certificate
from .noise import NoiseError, NoiseState, dh

VerifyCertificate = Callable[[bytes, bytes], None]


def _key(value: bytes, name: str) -> bytes:
    if not isinstance(value, bytes) or len(value) != 32:
        raise NoiseError(f"{name} must be 32 bytes")
    return value


def _public(private_key: bytes) -> bytes:
    return curve.public_from_private(_key(private_key, "private key"))


@dataclass(frozen=True)
class ServerHello:
    ephemeral: bytes
    static: bytes
    certificate: bytes


@dataclass(frozen=True)
class ClientFinish:
    static: bytes
    payload: bytes


class ClientXX:
    """Client side of the exact server-hello/finish sequence."""

    def __init__(self, ephemeral_private: bytes, static_private: bytes) -> None:
        self.ephemeral_private = _key(ephemeral_private, "client ephemeral private key")
        self.static_private = _key(static_private, "client static private key")
        self.ephemeral = _public(self.ephemeral_private)
        self.static = _public(self.static_private)
        self.noise = NoiseState()
        self.noise.authenticate(self.ephemeral)
        self._stage = "hello"

    def client_hello(self) -> bytes:
        if self._stage != "hello":
            raise NoiseError("client hello already sent")
        self._stage = "server-hello"
        return self.ephemeral

    def accept_server_hello(
        self,
        hello: ServerHello,
        verify_certificate: VerifyCertificate,
        finish_payload: bytes,
    ) -> ClientFinish:
        if self._stage != "server-hello":
            raise NoiseError("unexpected server hello")
        server_ephemeral = _key(hello.ephemeral, "server ephemeral public key")
        self.noise.authenticate(server_ephemeral)
        self.noise.mix_dh(self.ephemeral_private, server_ephemeral)
        server_static = self.noise.decrypt(hello.static)
        if len(server_static) != 32:
            raise NoiseError("invalid server static-key length")
        self.noise.mix_dh(self.ephemeral_private, server_static)
        certificate = self.noise.decrypt(hello.certificate)
        # This callback is intentionally before encrypting/mixing client static.
        verify_certificate(certificate, server_static)
        encrypted_static = self.noise.encrypt(self.static)
        self.noise.mix_dh(self.static_private, server_ephemeral)
        encrypted_payload = self.noise.encrypt(finish_payload)
        self._stage = "finished"
        return ClientFinish(encrypted_static, encrypted_payload)

    def accept_server_hello_with_certificate(
        self,
        hello: ServerHello,
        finish_payload: bytes,
        *,
        now: int,
    ) -> ClientFinish:
        """Accept a server hello using the production WACert verifier."""
        return self.accept_server_hello(
            hello,
            lambda certificate, server_static: verify_server_certificate(
                certificate, server_static, now=now
            ),
            finish_payload,
        )


class ServerXX:
    """Server side of the minimal offline XX flow."""

    def __init__(self, ephemeral_private: bytes, static_private: bytes) -> None:
        self.ephemeral_private = _key(ephemeral_private, "server ephemeral private key")
        self.static_private = _key(static_private, "server static private key")
        self.ephemeral = _public(self.ephemeral_private)
        self.static = _public(self.static_private)
        self.noise = NoiseState()
        self._stage = "hello"

    def accept_client_hello(self, client_ephemeral: bytes, certificate: bytes) -> ServerHello:
        if self._stage != "hello":
            raise NoiseError("client hello already accepted")
        client_ephemeral = _key(client_ephemeral, "client ephemeral public key")
        self.noise.authenticate(client_ephemeral)
        self.noise.authenticate(self.ephemeral)
        self.noise.mix_dh(self.ephemeral_private, client_ephemeral)
        encrypted_static = self.noise.encrypt(self.static)
        self.noise.mix_dh(self.static_private, client_ephemeral)
        encrypted_certificate = self.noise.encrypt(certificate)
        self._stage = "client-finish"
        return ServerHello(self.ephemeral, encrypted_static, encrypted_certificate)

    def accept_client_finish(self, finish: ClientFinish) -> bytes:
        if self._stage != "client-finish":
            raise NoiseError("unexpected client finish")
        client_static = self.noise.decrypt(finish.static)
        if len(client_static) != 32:
            raise NoiseError("invalid client static-key length")
        self.noise.mix_dh(self.ephemeral_private, client_static)
        payload = self.noise.decrypt(finish.payload)
        self._stage = "finished"
        return payload
