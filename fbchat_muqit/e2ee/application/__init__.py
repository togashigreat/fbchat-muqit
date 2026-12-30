"""Layer B: protobuf → public models.

This package converts wire values into the typed public models in
:mod:`fbchat_muqit.models`.  It is the only place that knows both a
protobuf message and a public model; nothing in ``models/`` imports this
package, and this package never imports the media or connection layers.

Modules:

* :mod:`.envelope` — the ``MessageTransport`` → ``MessageApplication`` →
  ``ConsumerApplication`` chain, and the per-branch decode into a model.
* :mod:`.keys` — ``WACommon.MessageKey`` construction, which actions need to
  name their target.
* :mod:`.text_messages` — outbound plain-text consumer applications.
"""
from __future__ import annotations

from .actions import (
    ActionTransport,
    build_consumer_application,
    build_edit,
    build_reaction,
    build_revoke,
    transport_for,
)
from .envelope import (
    ConsumerEnvelope,
    DecodedApplication,
    MessageContext,
    ReceiveApplicationError,
    RECOGNIZED_SUB_PROTOCOLS,
    UnsupportedApplicationEnvelope,
    decode_application,
    decode_consumer_application,
)
from .keys import build_message_key, received_message_key
from .text_messages import build_text_message

__all__ = [
    # actions
    "ActionTransport",
    "build_consumer_application",
    "build_edit",
    "build_reaction",
    "build_revoke",
    "transport_for",
    # envelope
    "ConsumerEnvelope",
    "DecodedApplication",
    "MessageContext",
    "ReceiveApplicationError",
    "RECOGNIZED_SUB_PROTOCOLS",
    "UnsupportedApplicationEnvelope",
    "decode_application",
    "decode_consumer_application",
    "build_message_key",
    "received_message_key",
    # outbound text
    "build_text_message",
]
