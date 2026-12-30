"""Thread settings returned by ``get_thread_settings``.

This is a plain value object: nothing here is cached or persisted.  It exists
only because E2EE threads cannot currently be read (see
:class:`~fbchat_muqit.exception.errors.E2EEThreadSettingsUnavailable`), so the
return type documents exactly which fields are known for the threads that *can*
be read.
"""
from __future__ import annotations

from typing import Optional

from msgspec import Struct, field

__all__ = ["ThreadSettings"]

class ThreadSettings(Struct):
    """Nickname / theme / quick-reaction state of a thread.

    For an ordinary thread every field comes from the GraphQL thread view, so
    ``observed`` is ``True``.  ``observed`` is ``False`` only for a value that
    could not be read at all.
    """

    thread_key: int
    nicknames: dict[str, str] = field(default_factory=dict)
    """``{participant_id: nickname}``."""

    theme_fbid: Optional[str] = None
    """Current theme id."""

    custom_emoji: Optional[str] = None
    """The theme's emoji, when the theme carries one."""

    quick_reaction: Optional[str] = None
    """The thread's quick-reaction emoji."""

    observed: bool = False
    """Whether the values were read from the server."""
