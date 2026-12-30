"""Value types for the WhatsApp binary node codec."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Mapping

@dataclass(frozen=True)
class JID:
    user: str
    server: str
    device: int = 0
    integrator: int = 0
    agent: int = 0

@dataclass
class Node:
    tag: str
    attrs: Mapping[str, Any] | None = None
    content: Any = None

    def __post_init__(self) -> None:
        if not isinstance(self.tag, str) or not self.tag:
            raise ValueError("node tag must be a non-empty string")
        self.attrs = dict(self.attrs or {})

    @property
    def attributes(self) -> dict[str, Any]:
        return dict(self.attrs or {})
