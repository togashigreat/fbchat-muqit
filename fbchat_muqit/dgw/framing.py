"""DGW stream-group web socket framing.

The frame layout below was recovered from the browser client's bundled codec
(``DGWCppBridge``, an asm.js build of the C++ codec) and cross-checked against
the fixtures verified offline from that bundle.

A stream-group frame is::

    type      : u8
    stream_id : u16, little-endian        (grouped frames only)
    length    : u24, little-endian        (grouped frames only, except EndOfData)
    body      : ``length`` bytes

``StreamGroup_Data`` bodies begin with a ``u16`` flag word:
bit 15 requests an acknowledgement and the low 15 bits carry the ack id.

``StreamGroup_EndOfData`` has no length field and no body (3 bytes total).

This module is pure framing. It does not parse the Thrift payloads; see
:mod:`fbchat_muqit.dgw.thrift`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

# Frame types (see the ``DgwFrameType`` enum in the browser constants).
FRAME_EMPTY = 0x02
FRAME_DRAIN = 0x03
FRAME_DEAUTH = 0x04
FRAME_SMALL_ACK = 0x07
FRAME_PING = 0x09
FRAME_PONG = 0x0A
FRAME_ACK = 0x0C
FRAME_DATA = 0x0D
FRAME_END_OF_DATA = 0x0E
FRAME_ESTABLISH_STREAM = 0x0F

#: Frames that consist of the type octet alone.
_BODYLESS = {FRAME_EMPTY, FRAME_DEAUTH, FRAME_PING, FRAME_PONG}
#: Frames whose body is just a drain reason octet.
_DRAIN = FRAME_DRAIN

#: Set in the Data flag word to request an acknowledgement.
ACK_FLAG = 0x8000
ACK_ID_MASK = 0x7FFF

_MAX_STREAM_ID = 0xFFFF
_MAX_LENGTH = 0xFFFFFF


class DGWFramingError(ValueError):
    """Raised when a frame cannot be encoded or decoded."""


@dataclass(frozen=True)
class DGWFrame:
    """A decoded stream-group frame."""

    frame_type: int
    stream_id: Optional[int] = None
    payload: bytes = b""
    ack_id: Optional[int] = None
    ack_requested: bool = False


def _check_stream_id(stream_id: int) -> None:
    if not 0 <= stream_id <= _MAX_STREAM_ID:
        raise DGWFramingError(f"stream id out of range: {stream_id}")


def _header(frame_type: int, stream_id: int, length: int) -> bytes:
    _check_stream_id(stream_id)
    if not 0 <= length <= _MAX_LENGTH:
        raise DGWFramingError(f"body length out of range: {length}")
    return (
        frame_type.to_bytes(1, "little")
        + stream_id.to_bytes(2, "little")
        + length.to_bytes(3, "little")
    )


def encode_establish_stream(stream_id: int, headers: bytes) -> bytes:
    """Encode ``StreamGroup_EstabStream`` carrying the UTF-8 header map."""
    return _header(FRAME_ESTABLISH_STREAM, stream_id, len(headers)) + bytes(headers)


def encode_data(
    stream_id: int,
    payload: bytes,
    *,
    ack_id: int = 0,
    request_ack: bool = False,
) -> bytes:
    """Encode ``StreamGroup_Data``.

    ``request_ack`` asks the peer to send an :func:`encode_ack` for
    ``ack_id`` (0-32767).
    """
    if not 0 <= ack_id <= ACK_ID_MASK:
        raise DGWFramingError(f"ack id out of range: {ack_id}")
    flags = ack_id | (ACK_FLAG if request_ack else 0)
    body = flags.to_bytes(2, "little") + bytes(payload)
    return _header(FRAME_DATA, stream_id, len(body)) + body


def encode_ack(stream_id: int, ack_id: int) -> bytes:
    """Encode ``StreamGroup_Ack``."""
    if not 0 <= ack_id <= ACK_ID_MASK:
        raise DGWFramingError(f"ack id out of range: {ack_id}")
    return _header(FRAME_ACK, stream_id, 2) + ack_id.to_bytes(2, "little")


def encode_end_of_data(stream_id: int) -> bytes:
    """Encode ``StreamGroup_EndOfData`` (type + stream id only)."""
    _check_stream_id(stream_id)
    return FRAME_END_OF_DATA.to_bytes(1, "little") + stream_id.to_bytes(2, "little")


def encode_ping() -> bytes:
    return bytes([FRAME_PING])


def encode_pong() -> bytes:
    return bytes([FRAME_PONG])


class FrameDecoder:
    """Incremental decoder for a byte stream of DGW frames.

    Feed arbitrary chunks; complete frames are returned and partial data is
    retained until the rest arrives.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> List[DGWFrame]:
        self._buffer.extend(data)
        frames: List[DGWFrame] = []
        while True:
            frame = self._decode_one()
            if frame is None:
                break
            frames.append(frame)
        return frames

    def _decode_one(self) -> Optional[DGWFrame]:
        buf = self._buffer
        if not buf:
            return None
        frame_type = buf[0]

        if frame_type in _BODYLESS:
            del buf[:1]
            return DGWFrame(frame_type)

        if frame_type == _DRAIN:
            if len(buf) < 2:
                return None
            reason = buf[1]
            del buf[:2]
            return DGWFrame(frame_type, payload=bytes([reason]))

        if len(buf) < 3:
            return None
        stream_id = int.from_bytes(buf[1:3], "little")

        if frame_type == FRAME_END_OF_DATA:
            del buf[:3]
            return DGWFrame(frame_type, stream_id=stream_id)

        if len(buf) < 6:
            return None
        length = int.from_bytes(buf[3:6], "little")
        total = 6 + length
        if len(buf) < total:
            return None
        body = bytes(buf[6:total])
        del buf[:total]

        if frame_type == FRAME_ACK:
            if length < 2:
                raise DGWFramingError("ACK frame body shorter than 2 bytes")
            return DGWFrame(
                frame_type,
                stream_id=stream_id,
                ack_id=int.from_bytes(body[:2], "little"),
            )

        if frame_type == FRAME_DATA:
            if length < 2:
                raise DGWFramingError("DATA frame body shorter than 2 bytes")
            flags = int.from_bytes(body[:2], "little")
            return DGWFrame(
                frame_type,
                stream_id=stream_id,
                payload=body[2:],
                ack_id=flags & ACK_ID_MASK,
                ack_requested=bool(flags & ACK_FLAG),
            )

        return DGWFrame(frame_type, stream_id=stream_id, payload=body)
