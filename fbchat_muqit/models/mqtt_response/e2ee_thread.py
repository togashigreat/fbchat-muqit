"""Parsing for the task-388 E2EE thread provisioning response.

Task 388 (``CreateWhatsAppThreadTask``) asks Lightspeed to set up an encrypted
one-to-one thread with a Messenger user.  The server answers either with an
error or with ``issueNewTask`` entries — in practice task 209
(``CreateThreadTask``), carrying the real thread-key queue and the task payload
to submit next.

The response is a Lightspeed step tree in two possible encodings: named
operation arrays (``[5, "issueNewTask", queue, [19, "209"], payload, ...]``)
or a ``{"issueNewTask": [[queue, context, payload]]}`` dictionary.  Both are
handled here so the client can submit the follow-up without guessing.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from msgspec import Struct

__all__ = [
    "IssueNewTask",
    "E2EEThreadResponse",
    "E2EEThreadProvisioned",
    "parse_e2ee_thread_response",
]


class IssueNewTask(Struct, frozen=True):
    """One server-requested task to submit after task 388."""

    queue_name: str
    context: int
    task_value: str


class E2EEThreadResponse(Struct, frozen=True):
    """Parsed task-388 reply: follow-up tasks or a server error."""

    follow_up_tasks: tuple[IssueNewTask, ...] = ()
    error: Optional[str] = None


class E2EEThreadProvisioned(Struct, frozen=True):
    """Result of provisioning one encrypted one-to-one thread."""

    offline_thread_key: int
    request_count: int


def _unwrap(value: Any) -> Any:
    """Unwrap a raw table value such as ``[19, "209"]`` or ``[9]``."""
    if isinstance(value, list) and len(value) == 2 and value[0] == 19:
        return value[1]
    if isinstance(value, list) and value == [9]:
        return None
    return value


def _entry(value: Any) -> IssueNewTask:
    if isinstance(value, dict):
        queue = value.get("queue_name", value.get("queueName"))
        context = value.get("context")
        task_value = value.get("task_value", value.get("taskValue"))
    elif isinstance(value, list) and len(value) >= 3:
        queue, context, task_value = value[:3]
    else:
        raise ValueError("malformed issueNewTask entry")
    queue = _unwrap(queue)
    context = _unwrap(context)
    task_value = _unwrap(task_value)
    if isinstance(context, str) and context.isdigit():
        context = int(context)
    if not isinstance(queue, str) or not queue:
        raise ValueError("issueNewTask entry has no queue name")
    if isinstance(context, bool) or not isinstance(context, int):
        raise ValueError("issueNewTask entry has no integer task label")
    if not isinstance(task_value, str):
        raise ValueError("issueNewTask entry has no task payload")
    return IssueNewTask(queue_name=queue, context=context, task_value=task_value)


def _error_text(value: Any) -> str:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, list) and len(value) >= 4:
        # [5, "issueNewError", code, id, reason, message, ...]
        reason = _unwrap(value[-2])
        message = _unwrap(value[-1])
        return str(message or reason or "server reported an error")
    return "server reported an error"


def _collect(node: Any, tasks: list[IssueNewTask], errors: list[str]) -> None:
    if isinstance(node, dict):
        for key, child in node.items():
            if key in ("issueNewTask", "LSIssueNewTask"):
                entries = child if isinstance(child, list) else [child]
                if entries and not isinstance(entries[0], (list, dict)):
                    entries = [entries]
                for entry in entries:
                    tasks.append(_entry(entry))
            elif key in ("issueNewError", "LSIssueNewError"):
                errors.append(_error_text(child))
            elif isinstance(child, (list, dict)):
                _collect(child, tasks, errors)
        return
    if not isinstance(node, list):
        return
    index = 0
    while index < len(node):
        child = node[index]
        if child == "issueNewTask" and index + 3 < len(node):
            tasks.append(_entry(node[index + 1:index + 4]))
            index += 4
            continue
        if child == "issueNewError" and index + 4 < len(node):
            errors.append(_error_text(node[index + 1:index + 5]))
            index += 5
            continue
        if isinstance(child, (list, dict)):
            _collect(child, tasks, errors)
        index += 1


def parse_e2ee_thread_response(data: str) -> E2EEThreadResponse:
    """Parse one ``/ls_resp`` payload for task 388.

    Raises ``ValueError`` when the payload is not JSON or an
    ``issueNewTask`` entry is structurally invalid.
    """
    try:
        payload = json.loads(data)
    except (TypeError, ValueError) as exc:
        raise ValueError("malformed E2EE thread provisioning response") from exc
    if isinstance(payload, dict) and payload.get("error"):
        return E2EEThreadResponse(error=str(payload["error"]))
    tasks: list[IssueNewTask] = []
    errors: list[str] = []
    _collect(payload, tasks, errors)
    return E2EEThreadResponse(
        follow_up_tasks=tuple(tasks),
        error=errors[0] if errors else None,
    )
