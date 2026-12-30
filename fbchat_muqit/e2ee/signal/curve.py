"""Curve25519 primitives: X25519 agreement, XEdDSA signatures, key clamping.

Behaviour of the Signal Curve25519 primitives:

- private keys are stored **clamped** (``s[0] &= 248; s[31] &= 127;
  s[31] |= 64``) exactly as Signal key generation does;
- X25519 agreement is the raw shared secret (no KDF applied here);
- XEdDSA sign (per Signal's XEdDSA v1 spec, as implemented by the reference):
  the Edwards public key sign bit is packed into ``signature[63]``;
- XEdDSA verify uses the Montgomery -> Edwards conversion proven in the U-10
  experiment (``xeddsa.curve25519_pub_to_ed25519_pub`` + sign-bit restore).

Public keys appear in two forms: **raw** 32-byte Montgomery u-coordinates and
**serialized** 33-byte values with the leading ``DJB_TYPE`` (0x05) prefix, as
produced by the Signal serializer.  Serializers and protocol messages
always carry the serialized form.

No private key material is ever logged.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Callable

from .errors import InvalidKeyError, InvalidKeyTypeError

DJB_TYPE = 0x05
KEY_SIZE = 32
SIGNATURE_SIZE = 64

# Randomness provider: called with a byte count, returns that many bytes.
# Injectable so tests can drive fully deterministic sessions.
RandomProvider = Callable[[int], bytes]


def default_rng(n: int) -> bytes:
    """OS randomness, the default provider."""
    return secrets.token_bytes(n)


# --------------------------------------------------------------------------
# X25519 / clamping
# --------------------------------------------------------------------------


def clamp(scalar: bytes) -> bytes:
    """Apply RFC 7748 clamping to a 32-byte scalar (idempotent)."""
    if len(scalar) != KEY_SIZE:
        raise InvalidKeyError(f"scalar must be {KEY_SIZE} bytes, got {len(scalar)}")
    s = bytearray(scalar)
    s[0] &= 248
    s[31] &= 127
    s[31] |= 64
    return bytes(s)


def generate_private_key(rng: RandomProvider = default_rng) -> bytes:
    """Generate a fresh clamped private key (ecc.GenerateKeyPair behaviour)."""
    return clamp(rng(KEY_SIZE))


def public_from_private(private_key: bytes) -> bytes:
    """Raw Curve25519 public point of a clamped private key."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    pub = X25519PrivateKey.from_private_bytes(clamp(private_key)).public_key()
    return pub.public_bytes_raw()  # type: ignore[no-any-return]


def agree(our_private_key: bytes, their_public_key: bytes) -> bytes:
    """Raw X25519 shared secret (kdf.CalculateSharedSecret behaviour)."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )

    if len(their_public_key) != KEY_SIZE:
        raise InvalidKeyError(
            f"public key must be {KEY_SIZE} bytes, got {len(their_public_key)}"
        )
    try:
        return X25519PrivateKey.from_private_bytes(clamp(our_private_key)).exchange(
            X25519PublicKey.from_public_bytes(their_public_key)
        )
    except ValueError as exc:  # all-zero output (low-order input point)
        raise InvalidKeyError("X25519 agreement produced an all-zero secret") from exc


def serialize_public(public_key: bytes) -> bytes:
    """Prefix a raw 32-byte point with the DjbType byte (33-byte form)."""
    if len(public_key) != KEY_SIZE:
        raise InvalidKeyError(
            f"public key must be {KEY_SIZE} bytes, got {len(public_key)}"
        )
    return bytes([DJB_TYPE]) + public_key


def parse_public(serialized: bytes) -> bytes:
    """Strip the DjbType prefix from a serialized public key."""
    if len(serialized) == KEY_SIZE:
        return serialized
    if len(serialized) == KEY_SIZE + 1:
        if serialized[0] != DJB_TYPE:
            raise InvalidKeyTypeError(f"bad key type 0x{serialized[0]:02x}")
        return serialized[1:]
    raise InvalidKeyError(f"public key must be {KEY_SIZE} or 33 bytes, got {len(serialized)}")


class KeyPair:
    """A Curve25519 key pair.  ``private_key`` is stored clamped.

    Immutable by convention: never mutate the fields in place.
    """

    __slots__ = ("private_key", "public_key")

    def __init__(self, private_key: bytes, public_key: bytes) -> None:
        if len(private_key) != KEY_SIZE or len(public_key) != KEY_SIZE:
            raise InvalidKeyError("key material must be 32 bytes")
        self.private_key = private_key
        self.public_key = public_key

    @classmethod
    def create(cls, scalar: bytes) -> "KeyPair":
        """Key pair from a fixed scalar; the stored private key is clamped
        (ecc.CreateKeyPair behaviour)."""
        priv = clamp(scalar)
        return cls(priv, public_from_private(priv))

    @classmethod
    def generate(cls, rng: RandomProvider = default_rng) -> "KeyPair":
        """Fresh random key pair (ecc.GenerateKeyPair behaviour)."""
        return cls.create(generate_private_key(rng))

    def serialized_public(self) -> bytes:
        """0x05-prefixed 33-byte public form (the Signal serialized form)."""
        return serialize_public(self.public_key)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, KeyPair)
            and self.private_key == other.private_key
            and self.public_key == other.public_key
        )

    def __hash__(self) -> int:
        return hash((self.private_key, self.public_key))

    def __repr__(self) -> str:  # pragma: no cover - repr must never leak keys
        return "KeyPair(<secret>)"


# --------------------------------------------------------------------------
# XEdDSA verify (U-10 transformation)
# --------------------------------------------------------------------------


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify an XEdDSA signature made with the given Curve25519 public key.

    ``public_key`` is the raw 32-byte Montgomery point.  Implements the
    reference's XEdDSA verify via the equivalent transformation
    ``ed_y = (mont_x - 1) / (mont_x + 1)`` and Ed25519 verification with the
    signature's sign bit restored into the public key.
    """
    import xeddsa

    if len(public_key) != KEY_SIZE:
        raise InvalidKeyError(
            f"public key must be {KEY_SIZE} bytes, got {len(public_key)}"
        )
    if len(signature) != SIGNATURE_SIZE:
        return False
    ed_pub = bytearray(
        xeddsa.curve25519_pub_to_ed25519_pub(
            xeddsa.Curve25519Pub(public_key), False
        )
    )
    ed_pub[31] |= signature[63] & 0x80
    sig = bytearray(signature)
    sig[63] &= 0x7F
    return bool(
        xeddsa.ed25519_verify(
            xeddsa.Ed25519Signature(bytes(sig)),
            xeddsa.Ed25519Pub(bytes(ed_pub)),
            message,
        )
    )


# --------------------------------------------------------------------------
# XEdDSA sign
#
# The xeddsa package exposes verify but no Curve25519 sign, so the signing
# half is implemented here over a minimal pure-Python Edwards25519 core.
# The formulas follow RFC 8032 (twisted Edwards, a = -1) and reproduce
# the reference's signing bit for bit.
# --------------------------------------------------------------------------

_ED_P = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, _ED_P - 2, _ED_P)) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)
_ED_IDENT = (0, 1, 1, 0)  # extended-coordinate identity (X, Y, Z, T)


def _ed_inv(x: int) -> int:
    return pow(x, _ED_P - 2, _ED_P)


def _ed_xrecover(y: int) -> int:
    xx = (y * y - 1) * _ed_inv(_ED_D * y * y + 1)
    x = pow(xx, (_ED_P + 3) // 8, _ED_P)
    if (x * x - xx) % _ED_P != 0:
        x = (x * _ED_I) % _ED_P
    if x % 2 != 0:
        x = _ED_P - x
    return x


def _ed_add(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % _ED_P
    b = (y1 + x1) * (y2 + x2) % _ED_P
    c = 2 * t1 * t2 * _ED_D % _ED_P
    d = 2 * z1 * z2 % _ED_P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _ED_P, g * h % _ED_P, f * g % _ED_P, e * h % _ED_P)


def _ed_scalarmult(point: tuple[int, int, int, int], scalar: int) -> tuple[int, int, int, int]:
    result = _ED_IDENT
    addend = point
    while scalar > 0:
        if scalar & 1:
            result = _ed_add(result, addend)
        addend = _ed_add(addend, addend)
        scalar >>= 1
    return result


def _ed_base_point() -> tuple[int, int, int, int]:
    by = (4 * _ed_inv(5)) % _ED_P
    bx = _ed_xrecover(by)
    return (bx, by, 1, bx * by % _ED_P)


def _ed_encode(point: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = point
    zinv = _ed_inv(z)
    x = x * zinv % _ED_P
    y = y * zinv % _ED_P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _ed_public_from_private(private_key: bytes) -> bytes:
    """Edwards encoding of ``scalar * B`` for a clamped private key."""
    scalar = int.from_bytes(clamp(private_key), "little")
    return _ed_encode(_ed_scalarmult(_ed_base_point(), scalar))


def sign(
    private_key: bytes,
    message: bytes,
    nonce: bytes | None = None,
    rng: RandomProvider = default_rng,
) -> bytes:
    """XEdDSA sign.

    ``private_key`` is the 32-byte clamped Curve25519 private key.  ``nonce``
    is normally 64 random bytes; pass fixed bytes for deterministic known-
    answer tests.  The Edwards public key sign bit is packed into
    ``signature[63]``, exactly as the reference does.
    """
    import xeddsa

    if len(private_key) != KEY_SIZE:
        raise InvalidKeyError(
            f"private key must be {KEY_SIZE} bytes, got {len(private_key)}"
        )
    if nonce is None:
        nonce = rng(xeddsa.NONCE_SIZE)
    if len(nonce) != xeddsa.NONCE_SIZE:
        raise InvalidKeyError(f"nonce must be {xeddsa.NONCE_SIZE} bytes")

    clamped = clamp(private_key)
    # A = a * B in Edwards form; its encoding's top bit is the sign bit.
    public_ed = _ed_public_from_private(clamped)

    # r = SHA-512(0xFE ... || priv || msg || nonce), reduced mod L.
    diversifier = b"\xfe" + b"\xff" * 31
    r_digest = hashlib.sha512(diversifier + clamped + message + nonce).digest()
    r = int.from_bytes(r_digest, "little") % _ED_L

    base = _ed_base_point()
    big_r = _ed_encode(_ed_scalarmult(base, r))

    k = int.from_bytes(
        hashlib.sha512(big_r + public_ed + message).digest(), "little"
    ) % _ED_L

    a = int.from_bytes(clamped, "little")
    s = (k * a + r) % _ED_L

    signature = bytearray(big_r + s.to_bytes(32, "little"))
    signature[63] |= public_ed[31] & 0x80
    return bytes(signature)


__all__ = [
    "DJB_TYPE",
    "KEY_SIZE",
    "SIGNATURE_SIZE",
    "RandomProvider",
    "KeyPair",
    "agree",
    "clamp",
    "default_rng",
    "generate_private_key",
    "parse_public",
    "public_from_private",
    "serialize_public",
    "sign",
    "verify",
]
