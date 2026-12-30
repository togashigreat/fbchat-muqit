from __future__ import annotations
from typing import Any
class PreKeyError(ValueError):
    """Base class for offline prekey protocol failures."""
class PreKeyRequestError(PreKeyError):
    pass
class PreKeyResponseError(PreKeyError):
    def __init__(self, message: str, *, node: Any = None) -> None:
        super().__init__(message)
        self.node = node
