"""Single-event-loop in-memory cache for observed device lists."""
from __future__ import annotations

from ..transport import JID
from .model import ObservedDeviceList

class DeviceListCache:
    def __init__(self) -> None:
        self._values: dict[JID, ObservedDeviceList] = {}

    def put(self, result: ObservedDeviceList) -> None:
        if not isinstance(result, ObservedDeviceList):
            raise TypeError("result must be an ObservedDeviceList")
        self._values[result.owner_key] = result

    def peek(self, owner: JID) -> ObservedDeviceList | None:
        return self._values.get(owner)

    def get(self, owner: JID) -> ObservedDeviceList | None:
        result = self.peek(owner)
        return result if result is not None and result.devices else None

    def clear(self, owner: JID | None = None) -> None:
        if owner is None:
            self._values.clear()
        else:
            self._values.pop(owner, None)
