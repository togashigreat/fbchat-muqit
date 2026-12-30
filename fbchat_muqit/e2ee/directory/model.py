"""Immutable value objects for observed Messenger device lists."""
from __future__ import annotations

from dataclasses import dataclass

from ..transport import JID
from .errors import DeviceListResponseError

MESSENGER_SERVER = "msgr"
DEVICE_LIST_NAMESPACE = "fbid:devices"
DEVICE_LIST_CHUNK_SIZE = 15
MAX_DEVICE_ID = 65535


def _device_id(value: object, *, error: type[ValueError] = ValueError) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise error("device id must be an integer")
    if not 0 <= value <= MAX_DEVICE_ID:
        raise error(f"device id out of range: {value}")
    return value


@dataclass(frozen=True, slots=True)
class DeviceEntry:
    device_id: int
    identity: bytes | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_id", _device_id(self.device_id))
        if self.identity is not None:
            value = bytes(self.identity)
            if len(value) not in (32, 33):
                raise ValueError("device identity must be 32 or 33 bytes")
            if len(value) == 33 and value[0] != 0x05:
                raise ValueError("a 33-byte identity must carry the 0x05 prefix")
            object.__setattr__(self, "identity", value)

    @property
    def identity_key(self) -> bytes | None:
        """The 33-byte serialized identity key, or ``None`` when absent."""
        if self.identity is None:
            return None
        return self.identity if len(self.identity) == 33 else b"\x05" + self.identity

    def jid(self, owner: JID) -> JID:
        if not isinstance(owner, JID):
            raise TypeError("owner must be a JID")
        return JID(owner.user, MESSENGER_SERVER, self.device_id)


@dataclass(frozen=True, slots=True)
class ICDCState:
    """The server-signed device-identity list attached to a directory entry.

    ``signed`` is the opaque signed blob.  This implementation does not verify
    it (the reference discards it too), but preserving ``ts``/``seq``/``dirty``
    lets a caller detect that the list moved.
    """

    ts: int | None = None
    seq: int | None = None
    dirty: bool = False
    signed: bytes | None = None


@dataclass(frozen=True, slots=True)
class ObservedDeviceList:
    owner: JID
    devices: tuple[DeviceEntry, ...]
    dhash: str
    icdc: ICDCState | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.owner, JID) or not self.owner.user or self.owner.server != MESSENGER_SERVER:
            raise ValueError("owner must be a non-empty Messenger JID")
        if not isinstance(self.devices, tuple) or not all(isinstance(d, DeviceEntry) for d in self.devices):
            raise ValueError("devices must be a tuple of DeviceEntry")
        if not isinstance(self.dhash, str):
            raise ValueError("dhash must be a string")
        if self.icdc is not None and not isinstance(self.icdc, ICDCState):
            raise ValueError("icdc must be an ICDCState or None")

    @property
    def owner_key(self) -> JID:
        """The exact owner JID used as the in-memory cache key."""
        return self.owner
