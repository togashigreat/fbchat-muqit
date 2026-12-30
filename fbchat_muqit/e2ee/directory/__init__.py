"""Offline Messenger ``fbid:devices`` directory primitives."""
from .cache import DeviceListCache
from .directory import DeviceDirectory
from .errors import DirectoryError, DeviceListRequestError, DeviceListResponseError
from .model import (
    DEVICE_LIST_CHUNK_SIZE, DEVICE_LIST_NAMESPACE, MAX_DEVICE_ID,
    MESSENGER_SERVER, DeviceEntry, ICDCState, ObservedDeviceList,
)
from .parser import parse_device_list_result, parse_device_notification
from .request import (
    DEVICE_NOTIFY_CHUNK_SIZE, build_device_change_notify, build_device_list_requests,
)

__all__ = [
    "DirectoryError", "DeviceListRequestError", "DeviceListResponseError",
    "DeviceEntry", "ICDCState", "ObservedDeviceList", "DeviceListCache", "DeviceDirectory",
    "parse_device_list_result", "parse_device_notification",
    "build_device_list_requests", "build_device_change_notify",
    "MESSENGER_SERVER", "DEVICE_LIST_NAMESPACE", "DEVICE_LIST_CHUNK_SIZE",
    "DEVICE_NOTIFY_CHUNK_SIZE", "MAX_DEVICE_ID",
]
