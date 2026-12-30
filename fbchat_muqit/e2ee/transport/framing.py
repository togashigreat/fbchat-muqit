"""Offline post-handshake encrypted transport framing.

This module covers the encrypted transport layer and its three-byte framing
without creating sockets.
The two transport directions have independent keys and counters.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .noise import NoiseState, nonce

FRAME_LENGTH_SIZE = 3
FRAME_MAX_SIZE = 1 << 24
GCM_TAG_SIZE = 16
COUNTER_MAX = 1 << 32
MAX_PLAINTEXT_SIZE = FRAME_MAX_SIZE - GCM_TAG_SIZE - 1
TransportRole = Literal["client", "server"]


class TransportError(ValueError):
    """Invalid, unauthenticated, or exhausted encrypted transport state."""


def _key(value: bytes, name: str) -> bytes:
    if not isinstance(value, bytes) or len(value) != 32:
        raise TransportError(f"{name} must be 32 bytes")
    return value


def _counter(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TransportError("transport counter must be an integer")
    if not 0 <= value < COUNTER_MAX:
        raise TransportError("transport counter exhausted")
    return value


def generate_iv(counter: int) -> bytes:
    """Return eight zero bytes followed by a big-endian uint32 counter."""
    return nonce(_counter(counter))


def encode_frame(ciphertext: bytes) -> bytes:
    """Prefix one encrypted payload with its three-byte big-endian length."""
    if not isinstance(ciphertext, bytes):
        raise TransportError("ciphertext must be bytes")
    if len(ciphertext) >= FRAME_MAX_SIZE:
        raise TransportError("encrypted frame too large")
    return len(ciphertext).to_bytes(FRAME_LENGTH_SIZE, "big") + ciphertext


def decode_frame(frame: bytes) -> bytes:
    """Extract exactly one length-prefixed encrypted payload.

    This deliberately does not consume a transport counter; counter state is
    consumed only when a complete encrypted payload reaches ``receive``.
    """
    if not isinstance(frame, bytes):
        raise TransportError("frame must be bytes")
    if len(frame) < FRAME_LENGTH_SIZE:
        raise TransportError("truncated frame length")
    length = int.from_bytes(frame[:FRAME_LENGTH_SIZE], "big")
    if length >= FRAME_MAX_SIZE:
        raise TransportError("encrypted frame too large")
    expected = FRAME_LENGTH_SIZE + length
    if len(frame) < expected:
        raise TransportError("truncated encrypted frame")
    if len(frame) > expected:
        raise TransportError("trailing bytes after encrypted frame")
    return frame[FRAME_LENGTH_SIZE:]


@dataclass
class TransportState:
    """Directional post-handshake AES-GCM state.

    ``client`` maps the split result directly: split key zero is write and
    split key one is read. ``server`` reverses those directions, exactly as
    the two sides of the Noise handshake do.
    """

    write_key: bytes
    read_key: bytes
    write_counter: int = 0
    read_counter: int = 0

    def __post_init__(self) -> None:
        self.write_key = _key(self.write_key, "write key")
        self.read_key = _key(self.read_key, "read key")
        if not isinstance(self.write_counter, int) or isinstance(self.write_counter, bool):
            raise TransportError("write counter must be an integer")
        if not isinstance(self.read_counter, int) or isinstance(self.read_counter, bool):
            raise TransportError("read counter must be an integer")
        if not 0 <= self.write_counter <= COUNTER_MAX:
            raise TransportError("write counter out of range")
        if not 0 <= self.read_counter <= COUNTER_MAX:
            raise TransportError("read counter out of range")

    @classmethod
    def from_split(cls, split: tuple[bytes, bytes], role: TransportRole) -> "TransportState":
        """Construct directional state from ``NoiseState.split()`` output."""
        if role not in ("client", "server"):
            raise TransportError("role must be 'client' or 'server'")
        if not isinstance(split, tuple) or len(split) != 2:
            raise TransportError("key split must contain write and read keys")
        write, read = (_key(split[0], "split write key"), _key(split[1], "split read key"))
        return cls(write, read) if role == "client" else cls(read, write)

    @classmethod
    def from_noise(cls, noise: NoiseState, role: TransportRole) -> "TransportState":
        """Construct transport state by reusing the completed Noise key split."""
        if not isinstance(noise, NoiseState):
            raise TransportError("noise state must be a NoiseState")
        return cls.from_split(noise.split(), role)

    def _write_counter(self) -> int:
        return _counter(self.write_counter)

    def _take_read_counter(self) -> int:
        counter = _counter(self.read_counter)
        # The read counter is incremented before authentication is checked. Keep the
        # increment even when AES-GCM rejects the ciphertext.
        self.read_counter += 1
        return counter

    def send(self, plaintext: bytes) -> bytes:
        """Encrypt plaintext and return one complete serialized frame."""
        if not isinstance(plaintext, bytes):
            raise TransportError("plaintext must be bytes")
        if len(plaintext) > MAX_PLAINTEXT_SIZE:
            raise TransportError("plaintext too large for encrypted frame")
        counter = self._write_counter()
        ciphertext = AESGCM(self.write_key).encrypt(
            generate_iv(counter), plaintext, None
        )
        frame = encode_frame(ciphertext)
        self.write_counter += 1
        return frame

    def receive(self, frame: bytes) -> bytes:
        """Authenticate and decrypt one complete serialized frame."""
        ciphertext = decode_frame(frame)
        counter = self._take_read_counter()
        try:
            return AESGCM(self.read_key).decrypt(
                generate_iv(counter), ciphertext, None
            )
        except InvalidTag as exc:
            raise TransportError("invalid encrypted transport frame") from exc


class MemoryDuplexEndpoint:
    """One socket-free endpoint of a paired encrypted transport."""

    def __init__(self, state: TransportState) -> None:
        self.state = state
        self._incoming: deque[bytes] = deque()
        self._peer: MemoryDuplexEndpoint | None = None

    def send(self, plaintext: bytes) -> None:
        """Encrypt and enqueue a frame for the peer."""
        if self._peer is None:
            raise TransportError("duplex endpoint is not connected")
        self._peer._incoming.append(self.state.send(plaintext))

    def send_raw(self, frame: bytes) -> None:
        """Enqueue raw wire data for deterministic malformed-frame tests."""
        if self._peer is None:
            raise TransportError("duplex endpoint is not connected")
        if not isinstance(frame, bytes):
            raise TransportError("frame must be bytes")
        self._peer._incoming.append(frame)

    def receive(self) -> bytes:
        """Decode the next queued frame, or fail if none is available."""
        if not self._incoming:
            raise TransportError("no frame available")
        return self.state.receive(self._incoming.popleft())

    def pending(self) -> int:
        return len(self._incoming)


@dataclass(frozen=True)
class MemoryDuplex:
    """A connected client/server pair with no network dependencies."""

    client: MemoryDuplexEndpoint
    server: MemoryDuplexEndpoint

    @classmethod
    def from_split(cls, split: tuple[bytes, bytes]) -> "MemoryDuplex":
        client = MemoryDuplexEndpoint(TransportState.from_split(split, "client"))
        server = MemoryDuplexEndpoint(TransportState.from_split(split, "server"))
        client._peer = server
        server._peer = client
        return cls(client, server)

    @classmethod
    def from_noise(cls, noise: NoiseState) -> "MemoryDuplex":
        return cls.from_split(noise.split())


__all__ = [
    "COUNTER_MAX",
    "FRAME_LENGTH_SIZE",
    "FRAME_MAX_SIZE",
    "GCM_TAG_SIZE",
    "MAX_PLAINTEXT_SIZE",
    "MemoryDuplex",
    "MemoryDuplexEndpoint",
    "TransportError",
    "TransportState",
    "decode_frame",
    "encode_frame",
    "generate_iv",
]
