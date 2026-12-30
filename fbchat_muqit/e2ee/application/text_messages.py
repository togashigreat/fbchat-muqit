"""Builders for plain text consumer applications.

Outbound text has no media transport: it is a ``MessageText`` inside
``ConsumerApplication.payload.content.messageText``.  Mentions are carried in
the same message, as ``WACommon.Mention`` entries with a byte offset and length
into the text.
"""
from __future__ import annotations

from typing import Iterable, Optional

from ..armadillo.proto.waCommon import WACommon_pb2 as common_pb
from ..armadillo.proto.waConsumerApplication import WAConsumerApplication_pb2 as consumer_pb

__all__ = ["build_text_message"]


def build_text_message(
    text: str,
    *,
    mentions: Optional[Iterable[tuple[str, int, int]]] = None,
) -> consumer_pb.ConsumerApplication:
    """Build a ``messageText`` consumer application.

    ``mentions`` is an iterable of ``(user_id, offset, length)`` triples, in the
    order the caller wants them written.  ``offset`` and ``length`` are counted
    in characters of ``text``; a mention that points outside the text is
    rejected rather than sent, because a peer would render it attached to
    nothing.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a str")
    message = common_pb.MessageText()
    message.text = text
    for mention in mentions or ():
        try:
            user_id, offset, length = mention
        except (TypeError, ValueError) as exc:
            raise ValueError("each mention must be a (user_id, offset, length) triple") from exc
        if not isinstance(user_id, str) or not user_id:
            raise ValueError("mention user_id must be a non-empty str")
        for name, value in (("offset", offset), ("length", length)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"mention {name} must be an int")
            if value < 0:
                raise ValueError(f"mention {name} must be non-negative")
        if offset + length > len(text):
            raise ValueError("a mention must lie inside the message text")
        entry = message.mentions.add()
        entry.mentionedJID = user_id
        entry.offset = offset
        entry.length = length
    value = consumer_pb.ConsumerApplication()
    value.payload.content.messageText.CopyFrom(message)
    return value
