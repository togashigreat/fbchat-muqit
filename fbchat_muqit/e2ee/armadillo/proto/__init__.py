"""Protobuf modules used by the Messenger E2EE stack.

The ``*_pb2`` modules are generated from the ``.proto`` schemas vendored in the
subdirectories below; ``media_transport`` is the hand-written companion that wraps them
in ``WACommon.SubProtocol``.  The codec is re-exported here so callers do not need to
know the file layout.
"""
from .media_transport import (
    AudioTransportVersion,
    ContactTransportVersion,
    DocumentTransportVersion,
    ImageTransportVersion,
    MalformedTransportPayload,
    MediaTransportCodecError,
    MissingTransportPayload,
    MissingTransportVersion,
    StickerTransportVersion,
    TRANSPORT_VERSIONS,
    UnsupportedTransportVersion,
    VideoTransportVersion,
    wrap,
    unwrap,
)

__all__ = [
    "AudioTransportVersion",
    "ContactTransportVersion",
    "DocumentTransportVersion",
    "ImageTransportVersion",
    "MalformedTransportPayload",
    "MediaTransportCodecError",
    "MissingTransportPayload",
    "MissingTransportVersion",
    "StickerTransportVersion",
    "TRANSPORT_VERSIONS",
    "UnsupportedTransportVersion",
    "VideoTransportVersion",
    "wrap",
    "unwrap",
]
