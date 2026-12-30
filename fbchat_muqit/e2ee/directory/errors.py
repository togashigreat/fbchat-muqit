"""Errors raised by the offline Messenger device directory."""
from __future__ import annotations

from typing import Any


class DirectoryError(ValueError):
    """Base class for device-directory validation failures."""


class DeviceListRequestError(DirectoryError):
    """The inputs for a device-list request are invalid."""


class DeviceListResponseError(DirectoryError):
    """A device-list response has an invalid protocol shape."""

    def __init__(self, message: str, *, node: Any = None) -> None:
        super().__init__(message)
        self.node = node
