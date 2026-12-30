"""Pure connection-event classification and minimal post-Noise state."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .transport.node import Node


_MAX_DIAGNOSTIC_ITEMS = 32
_MAX_NODE_TAG_LENGTH = 64
_MAX_NAME_LENGTH = 64
_TRUNCATION_MARKER = "~truncated~"
_MIN_INT64 = -(1 << 63)
_MAX_INT64 = (1 << 63) - 1


class FailureReasonStatus(str, Enum):
    ABSENT = "absent"
    MALFORMED = "malformed"
    UNKNOWN = "unknown"
    KNOWN = "known"


class ReferenceFailurePolicy(str, Enum):
    EXPECTED_DISCONNECT = "expected_disconnect"
    LOGOUT = "logout"
    TEMPORARY_BAN = "temporary_ban"
    CLIENT_OUTDATED = "client_outdated"
    CAT_REFRESH_AND_RECONNECT = "cat_refresh_and_reconnect"
    AUTO_RECONNECT = "auto_reconnect"
    UNKNOWN_FAILURE = "unknown_failure"


# These values and labels mirror the connect-failure reason codes the server
# reports.  Values are intentionally kept local to this pure diagnostic
# projection; they do not implement reconnect policy.
_FAILURE_REASON_CATEGORIES = {
    400: "generic",
    401: "logged_out",
    402: "temporary_ban",
    403: "main_device_gone",
    405: "client_outdated",
    406: "unknown_logout",
    409: "bad_user_agent",
    413: "cat_expired",
    414: "cat_invalid",
    415: "not_found",
    418: "client_unknown",
    500: "internal_server_error",
    501: "experimental",
    503: "service_unavailable",
}

# This is observational only.  It mirrors the reference's connect-failure
# handler and performs none of the actions named by these labels.
_REFERENCE_FAILURE_POLICIES = {
    "logged_out": ReferenceFailurePolicy.LOGOUT,
    "main_device_gone": ReferenceFailurePolicy.LOGOUT,
    "unknown_logout": ReferenceFailurePolicy.LOGOUT,
    "temporary_ban": ReferenceFailurePolicy.TEMPORARY_BAN,
    "client_outdated": ReferenceFailurePolicy.CLIENT_OUTDATED,
    "cat_expired": ReferenceFailurePolicy.CAT_REFRESH_AND_RECONNECT,
    "cat_invalid": ReferenceFailurePolicy.CAT_REFRESH_AND_RECONNECT,
    "internal_server_error": ReferenceFailurePolicy.AUTO_RECONNECT,
    "service_unavailable": ReferenceFailurePolicy.AUTO_RECONNECT,
    "generic": ReferenceFailurePolicy.EXPECTED_DISCONNECT,
    "bad_user_agent": ReferenceFailurePolicy.EXPECTED_DISCONNECT,
    "not_found": ReferenceFailurePolicy.EXPECTED_DISCONNECT,
    "client_unknown": ReferenceFailurePolicy.EXPECTED_DISCONNECT,
    "experimental": ReferenceFailurePolicy.EXPECTED_DISCONNECT,
}


@dataclass(frozen=True, slots=True)
class FailureDiagnostic:
    category: str
    node_tag: str
    node_tag_truncated: bool
    attribute_names: tuple[str, ...]
    attribute_names_truncated: bool
    attribute_name_truncated: bool
    message_present: bool
    content_present: bool
    content_kind: str
    content_count: int
    content_truncated: bool
    child_tags: tuple[str, ...]
    child_tags_truncated: bool
    child_tag_truncated: bool
    reason_status: FailureReasonStatus
    reason: int | None
    reason_category: str | None

    def safe_fields(self) -> dict[str, object]:
        """Return only bounded, non-value diagnostic fields."""
        return {
            "category": self.category,
            "node_tag": self.node_tag,
            "node_tag_truncated": self.node_tag_truncated,
            "attribute_names": self.attribute_names,
            "attribute_names_truncated": self.attribute_names_truncated,
            "attribute_name_truncated": self.attribute_name_truncated,
            "message_present": self.message_present,
            "content_present": self.content_present,
            "content_kind": self.content_kind,
            "content_count": self.content_count,
            "content_truncated": self.content_truncated,
            "child_tags": self.child_tags,
            "child_tags_truncated": self.child_tags_truncated,
            "child_tag_truncated": self.child_tag_truncated,
            "reason_status": self.reason_status.value,
            "reason": self.reason,
            "reason_category": self.reason_category,
        }


def _truncate(value: str, limit: int) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    prefix_length = limit - len(_TRUNCATION_MARKER)
    return value[:prefix_length] + _TRUNCATION_MARKER, True


def _bounded_names(values: list[str], limit: int) -> tuple[tuple[str, ...], bool, bool]:
    ordered = tuple(sorted(values))
    selected = ordered[:_MAX_DIAGNOSTIC_ITEMS]
    bounded = tuple(_truncate(value, limit)[0] for value in selected)
    value_truncated = any(len(value) > limit for value in selected)
    return bounded, len(ordered) > _MAX_DIAGNOSTIC_ITEMS, value_truncated


def _parse_failure_reason(node: Node) -> tuple[FailureReasonStatus, int | None, str | None]:
    attrs = node.attributes
    if "reason" not in attrs:
        return FailureReasonStatus.ABSENT, None, None
    value = attrs["reason"]
    if not isinstance(value, str) or not value:
        return FailureReasonStatus.MALFORMED, None, None
    if value[0] in "+-":
        digits = value[1:]
    else:
        digits = value
    if not digits or not all("0" <= char <= "9" for char in digits):
        return FailureReasonStatus.MALFORMED, None, None
    try:
        reason = int(value, 10)
    except ValueError:
        return FailureReasonStatus.MALFORMED, None, None
    if not _MIN_INT64 <= reason <= _MAX_INT64:
        return FailureReasonStatus.MALFORMED, None, None
    category = _FAILURE_REASON_CATEGORIES.get(reason)
    if category is None:
        return FailureReasonStatus.UNKNOWN, reason, None
    return FailureReasonStatus.KNOWN, reason, category


def diagnose_failure_node(node: Node) -> FailureDiagnostic:
    """Project a failure Node into bounded, non-sensitive metadata."""
    if not isinstance(node, Node):
        raise TypeError("node must be a Node")
    attrs = node.attributes
    node_tag, node_tag_truncated = _truncate(node.tag, _MAX_NODE_TAG_LENGTH)
    attribute_names, attribute_names_truncated, attribute_name_truncated = _bounded_names(
        list(attrs), _MAX_NAME_LENGTH
    )
    content = node.content
    child_tag_truncated = False
    if content is None:
        content_kind = "absent"
        content_count = 0
        content_truncated = False
        child_tags = ()
        child_tags_truncated = False
        child_tag_truncated = False
        content_present = False
    elif isinstance(content, list):
        content_kind = "node_list"
        content_count = min(len(content), _MAX_DIAGNOSTIC_ITEMS)
        content_truncated = len(content) > _MAX_DIAGNOSTIC_ITEMS
        tags = [item.tag for item in content if isinstance(item, Node)]
        child_tags, child_tags_truncated, child_tag_truncated = _bounded_names(
            tags, _MAX_NODE_TAG_LENGTH
        )
        content_present = True
    elif isinstance(content, bytes):
        content_kind = "bytes"
        content_count = 1
        content_truncated = False
        child_tags = ()
        child_tags_truncated = False
        content_present = True
    elif isinstance(content, str):
        content_kind = "string"
        content_count = 1
        content_truncated = False
        child_tags = ()
        child_tags_truncated = False
        content_present = True
    else:
        content_kind = "other"
        content_count = 1
        content_truncated = False
        child_tags = ()
        child_tags_truncated = False
        content_present = True
    reason_status, reason, reason_category = _parse_failure_reason(node)
    return FailureDiagnostic(
        category="failure",
        node_tag=node_tag,
        node_tag_truncated=node_tag_truncated,
        attribute_names=attribute_names,
        attribute_names_truncated=attribute_names_truncated,
        attribute_name_truncated=attribute_name_truncated,
        message_present="message" in attrs,
        content_present=content_present,
        content_kind=content_kind,
        content_count=content_count,
        content_truncated=content_truncated,
        child_tags=child_tags,
        child_tags_truncated=child_tags_truncated,
        child_tag_truncated=child_tag_truncated,
        reason_status=reason_status,
        reason=reason,
        reason_category=reason_category,
    )


def classify_reference_failure_policy(
    diagnostic: FailureDiagnostic,
) -> ReferenceFailurePolicy:
    """Map safe failure metadata to reference behavior without performing it."""
    if not isinstance(diagnostic, FailureDiagnostic):
        raise TypeError("diagnostic must be a FailureDiagnostic")
    if diagnostic.reason_status is not FailureReasonStatus.KNOWN:
        return ReferenceFailurePolicy.UNKNOWN_FAILURE
    return _REFERENCE_FAILURE_POLICIES.get(
        diagnostic.reason_category, ReferenceFailurePolicy.UNKNOWN_FAILURE
    )


class NodeEventKind(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    STREAM_ERROR = "stream_error"
    XMLSTREAMEND = "xmlstreamend"
    IQ_RESPONSE = "iq_response"
    UNKNOWN = "unknown"


class LifecycleState(str, Enum):
    NOISE_CONNECTED = "noise_connected"
    AUTHENTICATED = "authenticated"


def classify_node(node: Node) -> NodeEventKind:
    if not isinstance(node, Node):
        raise TypeError("node must be a Node")
    if node.tag == "success":
        return NodeEventKind.SUCCESS
    if node.tag == "failure":
        return NodeEventKind.FAILURE
    if node.tag == "stream:error":
        return NodeEventKind.STREAM_ERROR
    if node.tag == "xmlstreamend":
        return NodeEventKind.XMLSTREAMEND
    if node.tag in {"iq", "ack"} and isinstance(node.attributes.get("id"), str):
        return NodeEventKind.IQ_RESPONSE
    return NodeEventKind.UNKNOWN


@dataclass
class ConnectionLifecycle:
    state: LifecycleState = LifecycleState.NOISE_CONNECTED

    def observe(self, node: Node) -> NodeEventKind:
        kind = classify_node(node)
        if kind is NodeEventKind.SUCCESS:
            self.state = LifecycleState.AUTHENTICATED
        return kind


__all__ = [
    "ConnectionLifecycle",
    "FailureDiagnostic",
    "FailureReasonStatus",
    "ReferenceFailurePolicy",
    "LifecycleState",
    "NodeEventKind",
    "classify_node",
    "classify_reference_failure_policy",
    "diagnose_failure_node",
]
