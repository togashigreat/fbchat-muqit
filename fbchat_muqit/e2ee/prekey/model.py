"""Transient Messenger prekey retrieval results."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any
from ..signal.keys import PreKeyBundle
from ..signal.protocol import SignalAddress
from ..transport import JID

@dataclass(frozen=True)
class PreKeySuccess:
    jid: JID
    address: SignalAddress
    bundle: PreKeyBundle

@dataclass(frozen=True)
class PreKeyFailure:
    jid: JID
    error: Exception | str

@dataclass(frozen=True)
class PreKeyResult:
    successes: tuple[PreKeySuccess, ...]
    failures: tuple[PreKeyFailure, ...]

    def by_jid(self) -> dict[JID, PreKeySuccess | PreKeyFailure]:
        return {item.jid: item for item in (*self.successes, *self.failures)}
