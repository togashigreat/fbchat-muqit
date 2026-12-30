"""Normalize received Armadillo XMA link shares into canonical messages.

Messenger sends Facebook link/post/reel shares in E2EE as an Armadillo
``extendedContentMessage`` instead of a ``consumerMessage``.  The captured
shape puts the share URL in a ``CTA.nativeURL`` and ``headerTitle``, with the
preview title/description in ``titleText``/``subtitleText`` and the receiver
fetch identifier in ``contentRef``.

Only this link-share shape is interpreted here.  Other XMA variants (contact
and location shares, or an unrecognized Armadillo branch) remain surfaced as
``UnsupportedApplicationMessage`` so they are never dropped or guessed at.
"""
from __future__ import annotations

import json
from typing import Optional

from google.protobuf.message import DecodeError

from ...models.attachment import ExternalAttachment
from ...models.message import Message, MessageType
from ..armadillo.proto.waArmadilloApplication import (
    WAArmadilloApplication_pb2 as armadillo_pb,
)
from .envelope import MessageContext, _common

__all__ = ["decode_armadillo_message"]


def _http_url(value: object) -> Optional[str]:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if candidate.startswith(("http://", "https://")):
        return candidate
    return None


def _share_url(xma) -> Optional[str]:
    """Pick the share URL from the CTA, falling back to XMA title fields."""
    for cta in xma.ctas:
        for name in ("nativeURL", "actionURL"):
            if cta.HasField(name):
                url = _http_url(getattr(cta, name))
                if url is not None:
                    return url
    for name in ("messageText", "headerTitle", "titleText", "targetUsername"):
        if xma.HasField(name):
            url = _http_url(getattr(xma, name))
            if url is not None:
                return url
    return None


def _content_ref_identifier(content_ref: str) -> str:
    """Read ``fetch_params.identifier`` from the XMA contentRef JSON, if valid."""
    if not content_ref:
        return ""
    try:
        value = json.loads(content_ref)
    except (TypeError, ValueError):
        return ""
    if not isinstance(value, dict):
        return ""
    fetch = value.get("fetch_params")
    if not isinstance(fetch, dict):
        return ""
    identifier = fetch.get("identifier")
    if isinstance(identifier, (str, int)) and not isinstance(identifier, bool):
        return str(identifier)
    return ""


def decode_armadillo_message(
    raw: bytes, context: MessageContext
) -> Optional[Message]:
    """Decode an Armadillo XMA link share into a canonical ``Message``.

    Returns ``None`` for a malformed payload or a branch that is not a
    recognized link share; the receiver then keeps the existing
    ``UnsupportedApplicationMessage`` fallback.
    """
    if not isinstance(raw, bytes) or not raw:
        return None
    application = armadillo_pb.Armadillo()
    try:
        application.ParseFromString(raw)
    except (DecodeError, TypeError, ValueError):
        return None
    if not application.HasField("payload"):
        return None
    if application.payload.WhichOneof("payload") != "content":
        return None
    content = application.payload.content
    if content.WhichOneof("content") != "extendedContentMessage":
        return None
    xma = content.extendedContentMessage
    url = _share_url(xma)
    if url is None:
        return None

    title = (
        xma.titleText.strip()
        if xma.HasField("titleText") and xma.titleText.strip()
        else None
    )
    description = (
        xma.subtitleText.strip()
        if xma.HasField("subtitleText") and xma.subtitleText.strip()
        else None
    )
    content_ref = xma.contentRef if xma.HasField("contentRef") else ""
    target_id = xma.targetID if xma.HasField("targetID") else ""
    identifier = _content_ref_identifier(content_ref) or target_id
    attachment = ExternalAttachment(
        id=identifier,
        url=url,
        media=None,
        title=title,
        description=description,
    )
    text = (
        xma.messageText.strip()
        if xma.HasField("messageText") and xma.messageText.strip()
        else url
    )
    return Message(
        **_common(context),
        message_type=MessageType.EXTERNAL_URL,
        text=text,
        attachments=(attachment,),
    )
