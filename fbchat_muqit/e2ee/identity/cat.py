"""Opaque CAT boundary for offline registration form construction.

A CAT is supplied by a future authenticated bootstrap phase.  This module
only carries already-obtained text and intentionally performs no acquisition,
refresh, cookie access, GraphQL, or network operation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class CAT(Protocol):
    """Minimal CAT interface accepted by pure form builders."""

    @property
    def token(self) -> str:
        """Opaque token text; callers must not log it."""
        ...


@dataclass(frozen=True, slots=True)
class OpaqueCAT:
    """An opaque CAT value whose token is excluded from ``repr``."""

    _token: str

    def __post_init__(self) -> None:
        if not isinstance(self._token, str) or not self._token:
            raise ValueError("CAT token must be non-empty text")

    @property
    def token(self) -> str:
        return self._token

    def __repr__(self) -> str:  # pragma: no cover - asserted by tests
        return "OpaqueCAT(<redacted>)"


__all__ = ["CAT", "OpaqueCAT"]
