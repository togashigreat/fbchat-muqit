"""Parser for the observed ``fbid:devices`` node response."""
from __future__ import annotations

from ..transport import JID, Node
from .errors import DeviceListResponseError
from .model import (
    DEVICE_LIST_NAMESPACE, MAX_DEVICE_ID, DeviceEntry, ICDCState,
    MESSENGER_SERVER, ObservedDeviceList,
)

def _child_identity(device: Node) -> bytes | None:
    """The device's identity public key, if the entry carries one."""
    for child in _children(device):
        if child.tag != "identity":
            continue
        value = child.content
        if isinstance(value, (bytes, bytearray)) and len(value) in (32, 33):
            return bytes(value)
        raise DeviceListResponseError(
            "device identity must be 32 or 33 bytes", node=child
        )
    return None

def _parse_icdc(user: Node) -> ICDCState | None:
    """The server-signed identity list, when present."""
    for child in _children(user):
        if child.tag != "icdc":
            continue
        attrs = child.attributes
        ts = attrs.get("ts")
        seq = attrs.get("seq")
        dirty = attrs.get("dirty") == "true"
        signed = child.content if isinstance(child.content, (bytes, bytearray)) else None
        return ICDCState(
            ts=ts if isinstance(ts, int) else None,
            seq=seq if isinstance(seq, int) else None,
            dirty=dirty,
            signed=bytes(signed) if signed is not None else None,
        )
    return None


def _children(node: Node) -> list[Node]:
    if node.content is None:
        return []
    if not isinstance(node.content, list):
        raise DeviceListResponseError("node content must be a child list", node=node)
    return [child for child in node.content if isinstance(child, Node)]


def _root(node: Node) -> Node:
    if not isinstance(node, Node):
        raise DeviceListResponseError("response must be a Node")
    if node.tag == "users":
        return node
    if node.tag != "iq":
        raise DeviceListResponseError("response must be users or iq", node=node)
    if node.attributes.get("type") == "error":
        raise DeviceListResponseError("device-list IQ returned an error", node=node)
    users = [child for child in _children(node) if child.tag == "users"]
    if len(users) != 1:
        raise DeviceListResponseError("IQ must contain exactly one users node", node=node)
    return users[0]


def _parse_id(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value > MAX_DEVICE_ID:
            raise DeviceListResponseError(f"device id out of range: {value}")
        return value if value >= 0 else None
    if not isinstance(value, str) or not value or value != value.strip() or not value.isdecimal():
        return None
    parsed = int(value)
    if parsed > MAX_DEVICE_ID:
        raise DeviceListResponseError(f"device id out of range: {value}")
    return parsed


def _parse_user_node(node: Node, owner: JID) -> ObservedDeviceList:
    """Parse the ``<devices>``/``<icdc>`` children of a user-bearing node.

    A ``<user>`` in an IQ result and a ``type="fbid:devices"`` notification
    carry the same children, so both entry points share this.
    """
    devices_node = next((child for child in _children(node) if child.tag == "devices"), None)
    if devices_node is None:
        return ObservedDeviceList(owner, (), "")
    dhash = devices_node.attributes.get("dhash", "")
    if not isinstance(dhash, str):
        raise DeviceListResponseError("dhash must be a string", node=devices_node)
    entries: list[DeviceEntry] = []
    for child in _children(devices_node):
        if child.tag != "device":
            continue
        parsed = _parse_id(child.attributes.get("id"))
        if parsed is not None:
            entries.append(DeviceEntry(parsed, _child_identity(child)))
    return ObservedDeviceList(owner, tuple(entries), dhash, _parse_icdc(node))


def parse_device_list_result(node: Node) -> tuple[ObservedDeviceList, ...]:
    users = _root(node)
    results: list[ObservedDeviceList] = []
    for user in _children(users):
        attrs = user.attributes
        owner = attrs.get("jid") if user.tag == "user" else None
        if not isinstance(owner, JID) or not owner.user or owner.server != MESSENGER_SERVER:
            continue
        results.append(_parse_user_node(user, owner))
    return tuple(results)


def parse_device_notification(node: Node) -> ObservedDeviceList | None:
    """Parse a ``<notification type="fbid:devices">`` device-list update.

    Shape (``WASmaxDevicesChangeNotificationRPC.parseChangeNotificationRequest``)::

        <notification type="fbid:devices" from="<userJid>" id="…" t="…">
          <devices dhash="…">…</devices>?
          <icdc ts seq dirty>…</icdc>?
        </notification>

    Returns ``None`` when the node is not a device notification, or carries no
    ``<devices>`` child (the client keeps its stored list in that case).
    """
    if not isinstance(node, Node) or node.tag != "notification":
        return None
    if node.attributes.get("type") != DEVICE_LIST_NAMESPACE:
        return None
    owner = node.attributes.get("from")
    if not isinstance(owner, JID) or not owner.user or owner.server != MESSENGER_SERVER:
        return None
    if not any(child.tag == "devices" for child in _children(node)):
        return None
    return _parse_user_node(node, owner)
