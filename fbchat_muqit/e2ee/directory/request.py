"""Pure construction of Messenger device-list requests."""
from __future__ import annotations

from collections.abc import Iterable

from ..transport import JID, Node
from .errors import DeviceListRequestError
from .model import DEVICE_LIST_CHUNK_SIZE, DEVICE_LIST_NAMESPACE, MESSENGER_SERVER


def build_device_list_requests(
    jids: Iterable[JID], *, iq_id: str, to: JID
) -> tuple[Node, ...]:
    values = tuple(jids)
    if not values:
        raise DeviceListRequestError("at least one JID is required")
    if not isinstance(iq_id, str) or not iq_id:
        raise DeviceListRequestError("iq_id must be a non-empty string")
    if not isinstance(to, JID):
        raise DeviceListRequestError("to must be a JID")
    for jid in values:
        if not isinstance(jid, JID) or not jid.user or jid.server != MESSENGER_SERVER:
            raise DeviceListRequestError("all users must be non-empty Messenger JIDs")
    requests = []
    for start in range(0, len(values), DEVICE_LIST_CHUNK_SIZE):
        users = [Node("user", {"jid": jid}) for jid in values[start:start + DEVICE_LIST_CHUNK_SIZE]]
        requests.append(Node("iq", {
            "type": "get", "xmlns": DEVICE_LIST_NAMESPACE, "id": iq_id, "to": to,
        }, [Node("users", content=users)]))
    return tuple(requests)


#: The reference caps a single notify batch at ``maxUsersForNotifyDeviceChange``
#: (``WANotifyDeviceChange``); 25 matches the device-list chunk size.
DEVICE_NOTIFY_CHUNK_SIZE = 25


def build_device_change_notify(
    users: Iterable[JID], *, iq_id: str, to: JID
) -> tuple[Node, ...]:
    """Build ``fbid:devices`` *set* IQs telling peers our device list changed.

    The Messenger client sends this to recent conversation participants after
    its own device list changes, so they discard cached device lists and stale
    sessions (``WANotifyDeviceChange`` → ``WASmaxDevicesNotifyRPC``)::

        <iq type="set" to="s.whatsapp.net" xmlns="fbid:devices">
          <users><user jid="…@msgr"/></users>
        </iq>

    Without it a peer has no protocol-level reason to refresh, which is how a
    stale per-device bundle survives on the sender side.
    """
    values = tuple(users)
    if not values:
        raise DeviceListRequestError("at least one user JID is required")
    if not isinstance(iq_id, str) or not iq_id:
        raise DeviceListRequestError("iq_id must be a non-empty string")
    if not isinstance(to, JID):
        raise DeviceListRequestError("to must be a JID")
    for jid in values:
        if not isinstance(jid, JID) or not jid.user or jid.server != MESSENGER_SERVER:
            raise DeviceListRequestError("all users must be non-empty Messenger JIDs")
    requests = []
    for start in range(0, len(values), DEVICE_NOTIFY_CHUNK_SIZE):
        batch = [
            Node("user", {"jid": jid})
            for jid in values[start:start + DEVICE_NOTIFY_CHUNK_SIZE]
        ]
        requests.append(Node("iq", {
            "type": "set", "xmlns": DEVICE_LIST_NAMESPACE, "id": iq_id, "to": to,
        }, [Node("users", content=batch)]))
    return tuple(requests)
