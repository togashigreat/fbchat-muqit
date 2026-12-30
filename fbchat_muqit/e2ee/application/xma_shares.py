"""Messenger XMA share builders: contact card, pinned location and links.

Messenger's own client does **not** render the WhatsApp
``ConsumerApplication.contactMessage`` / ``locationMessage`` branches for these
two features.  It sends an Armadillo ``extendedContentMessage`` (XMA) instead:

* **Contact** — ``targetType=MSG_CONTACT``, ``targetID`` = the shared profile's
  user id, two ``ctaType`` buttons (``contact_sharing_profile`` and
  ``contact_sharing_message``), ``titleText`` = display name,
  ``subtitleText`` = "Facebook".
* **Location** — ``targetType=MSG_LOCATION_SHARING_V2``, one CTA whose
  ``nativeURL`` is ``messenger://location_share?lat=<lat>&long=<lon>``,
  ``titleText`` = "Pinned Location", ``subtitleText`` = the address.
* **Link** — a Facebook share uses the receiver-fetch placeholder shape
  (``MSG_RECEIVER_FETCH`` with ``contentRef``) so the recipient's client can
  fetch the rich preview asynchronously; other links use
  ``MSG_EXTERNAL_LINK_SHARE``.  Both carry the resolved title/subtitle and a
  ``nativeURL`` CTA.

``previews`` (the profile, map or link thumbnail) are optional and need an
uploaded blob; callers may pass them.

The returned bytes are an Armadillo message.  Send them with
``sub_protocol="armadillo"``; :func:`fbchat_muqit.e2ee.attachments.send_contact_share`
and ``send_location_share`` do that for you.
"""
from __future__ import annotations

import json
from typing import Iterable, Optional

from ..armadillo.codec import ArmadilloEnvelope, CTA, ExtendedContent, SubProtocol
from ..armadillo.proto.media_transport import wrap
from ..armadillo.proto.waArmadilloXMA import WAArmadilloXMA_pb2 as xma
from ..armadillo.proto.waMediaTransport import WAMediaTransport_pb2 as media_pb

__all__ = [
    "CONTACT_TARGET_TYPE",
    "EXTERNAL_LINK_TARGET_TYPE",
    "FACEBOOK_LINK_TARGET_TYPE",
    "LOCATION_TARGET_TYPE",
    "build_contact_share",
    "build_image_preview",
    "build_link_share",
    "build_location_share",
    "location_share_uri",
]

_ContentType = xma.ExtendedContentMessage.ExtendedContentType
_Layout = xma.ExtendedContentMessage.XmaLayoutType
_Glyph = xma.ExtendedContentMessage.OverlayIconGlyph
_Button = xma.ExtendedContentMessage.CtaButtonType

CONTACT_TARGET_TYPE = _ContentType.MSG_CONTACT
LOCATION_TARGET_TYPE = _ContentType.MSG_LOCATION_SHARING_V2
FACEBOOK_LINK_TARGET_TYPE = _ContentType.MSG_RECEIVER_FETCH
EXTERNAL_LINK_TARGET_TYPE = _ContentType.MSG_EXTERNAL_LINK_SHARE


def location_share_uri(latitude: float, longitude: float) -> str:
    """The ``nativeURL`` Messenger uses for a pinned location."""
    return f"messenger://location_share?lat={latitude}&long={longitude}"


def _coordinate(value: object, name: str, limit: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    number = float(value)
    if not -limit <= number <= limit:
        raise ValueError(f"{name} must be between -{limit} and {limit}")
    return number


def build_image_preview(
    descriptor,
    width: int,
    height: int,
) -> SubProtocol:
    """Wrap an uploaded image descriptor as an XMA preview ``SubProtocol``.

    This is the ``ImageTransport`` (version 2) the Messenger client puts in
    ``extendedContentMessage.previews`` for a location (a map tile) or a
    contact card (the profile picture).  ``descriptor`` is a
    :class:`~fbchat_muqit.models.media.MediaDescriptor` from a media upload.
    """
    for value, name in ((width, "width"), (height, "height")):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive int")
    transport = media_pb.ImageTransport()
    # Captured official contact-card previews carry only the uploaded blob
    # fields plus the preview dimensions.  They deliberately omit fileLength
    # and thumbnail metadata; adding extra thumbnail fields there made native
    # clients fail to render the card ("Waiting for this message").
    media = transport.integral.transport
    media.integral.fileSHA256 = descriptor.file_sha256
    media.integral.mediaKey = descriptor.media_key
    media.integral.fileEncSHA256 = descriptor.file_enc_sha256
    media.integral.directPath = descriptor.direct_path
    if descriptor.media_key_timestamp is not None:
        media.integral.mediaKeyTimestamp = descriptor.media_key_timestamp
    media.ancillary.mimetype = descriptor.mimetype
    if descriptor.object_id is not None:
        media.ancillary.objectID = descriptor.object_id
    transport.ancillary.width = width
    transport.ancillary.height = height
    return SubProtocol.from_message(wrap(transport, 2))


def _previews(previews: Optional[Iterable[SubProtocol]]) -> tuple[SubProtocol, ...]:
    values = tuple(previews or ())
    for value in values:
        if not isinstance(value, SubProtocol):
            raise TypeError("previews must contain SubProtocol values")
    return values


def build_contact_share(
    profile_id: str | int,
    display_name: str,
    *,
    subtitle: str = "Facebook",
    previews: Optional[Iterable[SubProtocol]] = None,
    message_text: str = "",
) -> bytes:
    """Build the Armadillo bytes for a Messenger "Share contact" card.

    ``profile_id`` is the Facebook user id being shared; the client resolves the
    profile and message actions from it, so no URL is embedded.  ``message_text``
    is the optional accompanying text/caption carried by the card.
    """
    target = str(profile_id).strip()
    if not target.isdigit():
        raise ValueError("profile_id must be a numeric Facebook user id")
    if not isinstance(display_name, str) or not display_name:
        raise ValueError("display_name must be a non-empty str")
    if not isinstance(message_text, str):
        raise TypeError("message_text must be a str")

    content = ExtendedContent(
        target_type=CONTACT_TARGET_TYPE,
        target_id=target,
        xma_layout_type=_Layout.SINGLE,
        ctas=(
            CTA(button_type=_Button.OPEN_NATIVE),
            CTA(
                button_type=_Button.OPEN_NATIVE,
                title="Profile",
                cta_type="contact_sharing_profile",
            ),
            CTA(
                button_type=_Button.OPEN_NATIVE,
                title="Message",
                cta_type="contact_sharing_message",
            ),
        ),
        previews=_previews(previews),
        title_text=display_name,
        subtitle_text=subtitle,
        overlay_icon_glyph=_Glyph.NONE,
        message_text=message_text,
    )
    return ArmadilloEnvelope(content).to_bytes()


def build_location_share(
    latitude: float,
    longitude: float,
    *,
    title: str = "Pinned Location",
    subtitle: Optional[str] = None,
    previews: Optional[Iterable[SubProtocol]] = None,
) -> bytes:
    """Build the Armadillo bytes for a Messenger pinned-location share."""
    lat = _coordinate(latitude, "latitude", 90.0)
    lon = _coordinate(longitude, "longitude", 180.0)
    for value, name in ((title, "title"), (subtitle, "subtitle")):
        if value is not None and not isinstance(value, str):
            raise TypeError(f"{name} must be a str or None")

    content = ExtendedContent(
        target_type=LOCATION_TARGET_TYPE,
        target_id="",
        xma_layout_type=_Layout.SINGLE,
        ctas=(
            CTA(
                button_type=_Button.OPEN_NATIVE,
                native_url=location_share_uri(lat, lon),
            ),
        ),
        previews=_previews(previews),
        title_text=title,
        subtitle_text=subtitle,
        overlay_icon_glyph=_Glyph.NONE,
    )
    return ArmadilloEnvelope(content).to_bytes()


def _link_content_ref(identifier: str) -> str:
    """The captured ``contentRef`` shape for a Facebook receiver-fetch share."""
    return json.dumps(
        {
            "action_type": "SHARE",
            "content_type": "STATUSUPDATE",
            "fetch_params": {
                "identifier": identifier,
                "__typename": "XMSGMsgrReceiverFetchXmaUnifiedShareFetchParams",
            },
            "xma_content_type": 2000,
            "xma_content_type_namespace": "TAM",
            "__typename": "XMSGMsgrXmaContentRefDataclass",
        },
        separators=(",", ":"),
    )


def build_link_share(
    url: str,
    *,
    title: Optional[str] = None,
    description: Optional[str] = None,
    identifier: Optional[str] = None,
    is_facebook: bool = False,
) -> bytes:
    """Build the Armadillo bytes for a Messenger URL preview share.

    Facebook post shares use the receiver-fetch placeholder captured from the
    real client: ``MSG_RECEIVER_FETCH`` with a compact ``contentRef`` JSON
    string.  Other links use ``MSG_EXTERNAL_LINK_SHARE``.  No preview media is
    attached; the title, subtitle and CTA URL are enough for the native client
    to render the card without an extra upload.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("url must be a non-empty str")
    url = url.strip()
    for value, name in ((title, "title"), (description, "description")):
        if value is not None and not isinstance(value, str):
            raise TypeError(f"{name} must be a str or None")
    if identifier is not None:
        identifier = str(identifier).strip()
        if not identifier:
            identifier = None

    facebook = bool(is_facebook and identifier)
    target_type = FACEBOOK_LINK_TARGET_TYPE if facebook else EXTERNAL_LINK_TARGET_TYPE
    content = ExtendedContent(
        target_type=target_type,
        xma_layout_type=_Layout.SINGLE,
        ctas=(
            CTA(
                button_type=_Button.OPEN_NATIVE,
                native_url=url,
            ),
        ),
        content_ref=_link_content_ref(identifier) if facebook else None,
        header_title=url,
        title_text=title or None,
        subtitle_text=description or None,
        overlay_icon_glyph=_Glyph.NONE,
    )
    return ArmadilloEnvelope(content).to_bytes()
