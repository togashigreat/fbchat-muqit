"""Outcome of a message action that has a server response.

Reacting, unsending and editing are requests, not sends: the server either
accepts the task or reports an error.  Returning that verdict lets a caller
distinguish "done", "refused" and "submitted but unknown" instead of treating
every publish as success.
"""
from __future__ import annotations

from typing import Optional

from msgspec import Struct

__all__ = ["ActionResult"]


class ActionResult(Struct, frozen=True):
    """What the server said about one react/unsend/edit request.

    ``accepted`` is True only for a positively accepted action.  When it is
    False, :attr:`error` separates a definite rejection (the server returned an
    error) from an unknown outcome (the request went out but no usable response
    arrived).  Acceptance is a server acknowledgement, not proof that every
    participant's client has rendered the change.
    """

    accepted: bool
    error: Optional[str] = None

    @property
    def rejected(self) -> bool:
        """True when the server refused the action."""
        return not self.accepted and self.error is not None

    @property
    def unknown(self) -> bool:
        """True when the action was submitted but no verdict came back."""
        return not self.accepted and self.error is None
