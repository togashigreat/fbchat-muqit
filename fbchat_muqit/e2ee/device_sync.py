"""Device-list synchronisation operations (M12 D5/D7).

When an account's device list changes, Messenger tells recent conversation
participants so they drop cached device lists and stale sessions
(``WANotifyDeviceChange`` → ``WASmaxDevicesNotifyRPC``).  This module performs
that notification through a caller-supplied request seam.

It is a thin I/O wrapper over the pure builder in
:mod:`fbchat_muqit.e2ee.directory.request`; the stanza shape and chunking live
there so they can be tested without a socket.

**Internal — do not call directly from application code.** These operations are
sequenced and scheduled by :class:`fbchat_muqit.e2ee.device_lifecycle.DeviceLifecycle`,
which owns the ordering (rotate before publish, publish before notify) and the
retry/failure policy. Calling them out of order is how a device ends up with no
prekeys or a signed prekey nobody was told about.
"""
from __future__ import annotations

from collections.abc import Iterable

from .directory.request import build_device_change_notify
from .directory.errors import DeviceListResponseError
from .transport.node import JID, Node

DEFAULT_NOTIFY_TIMEOUT = 20.0

#: ``WAGlobals.getConfig().maxUsersForNotifyDeviceChange()``.  The reference
#: truncates to this many users before sending; more than one chunk would tell
#: the same peers twice.
MAX_NOTIFY_USERS = 25

#: The reference addresses these IQs to the server, not to a user JID.
SERVER_JID = JID("", "s.whatsapp.net")


def _validate_notify_response(response: Node) -> None:
    if not isinstance(response, Node):
        raise DeviceListResponseError("notify response must be a Node")
    if response.tag == "iq" and response.attributes.get("type") == "error":
        raise DeviceListResponseError("notify IQ returned an error", node=response)


async def notify_device_change(
    request,
    users: Iterable[JID],
    *,
    timeout: float = DEFAULT_NOTIFY_TIMEOUT,
    max_users: int = MAX_NOTIFY_USERS,
) -> int:
    """Tell ``users`` that this account's device list changed.

    ``request`` is the live request/response seam (``E2EEConnection.request`` or
    an equivalent).  At most ``max_users`` are notified, matching the client's
    cap; the caller's ordering decides which are kept.  Returns the number of
    users notified.  The first error propagates.
    """
    values = tuple(users)[:max_users]
    if not values:
        return 0
    stanzas = build_device_change_notify(
        values, iq_id="device-change-notify", to=SERVER_JID
    )
    for stanza in stanzas:
        _validate_notify_response(await request(stanza, timeout=timeout))
    return len(values)


async def notify_after_registration(
    request,
    peers: Iterable[JID],
    *,
    timeout: float = DEFAULT_NOTIFY_TIMEOUT,
) -> int:
    """Notify recent participants that this device just registered.

    The client runs this once, on first run after registration
    (``MAWTaskDefinitions`` task ``notifyDeviceRegistration``): it loads recent
    participants, caps them at ``maxUsersForNotifyDeviceChange``, and sends one
    ``notifyDeviceChange``.  Peers then drop cached device lists and stale
    sessions, which is the only protocol-level invalidation Messenger defines.

    ``Client`` supplies recent one-to-one participants from its thread list
    when a new device is registered.
    """
    return await notify_device_change(request, peers, timeout=timeout)


__all__ = [
    "DEFAULT_NOTIFY_TIMEOUT",
    "MAX_NOTIFY_USERS",
    "SERVER_JID",
    "notify_after_registration",
    "notify_device_change",
]
