"""Minimal Apache Thrift Compact Protocol codec for the DGW request stream.

Only the subset used by the presence request stream is implemented: structs,
i32/i64 (zig-zag varints), bool, binary/string and lists. The field numbers and
types mirror the browser serializers
(``RequestStreamSingleChannelSingleChannelRequestStreamSerializers`` and
``RequestStreamCommonRequestStreamCommonSerializers``).

Compact protocol reference (Apache Thrift):
https://github.com/apache/thrift/blob/master/doc/specs/thrift-compact-protocol.md
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

# Compact type ids.
CT_STOP = 0x00
CT_TRUE = 0x01
CT_FALSE = 0x02
CT_BYTE = 0x03
CT_I16 = 0x04
CT_I32 = 0x05
CT_I64 = 0x06
CT_DOUBLE = 0x07
CT_BINARY = 0x08
CT_LIST = 0x09
CT_SET = 0x0A
CT_MAP = 0x0B
CT_STRUCT = 0x0C


class ThriftError(ValueError):
    pass


def _zigzag(n: int, bits: int) -> int:
    return ((n << 1) ^ (n >> (bits - 1))) & ((1 << bits) - 1)


def _unzigzag(n: int) -> int:
    return (n >> 1) ^ -(n & 1)


class CompactWriter:
    """Encoder with a per-struct last-field-id stack (delta encoding)."""

    def __init__(self) -> None:
        self._out = bytearray()
        self._last: List[int] = []

    def to_bytes(self) -> bytes:
        return bytes(self._out)

    # -- primitives -----------------------------------------------------
    def _write_varint(self, value: int) -> None:
        while True:
            if value & ~0x7F:
                self._out.append((value & 0x7F) | 0x80)
                value >>= 7
            else:
                self._out.append(value & 0x7F)
                return

    # -- struct ---------------------------------------------------------
    def write_struct_begin(self) -> None:
        self._last.append(0)

    def write_struct_end(self) -> None:
        self._last.pop()

    def write_field_stop(self) -> None:
        self._out.append(CT_STOP)

    def write_field_begin(self, ftype: int, fid: int) -> None:
        delta = fid - self._last[-1]
        if 0 < delta <= 15:
            self._out.append((delta << 4) | ftype)
        else:
            self._out.append(ftype)
            self._write_varint(_zigzag(fid, 16))
        self._last[-1] = fid

    def write_field_end(self) -> None:
        pass

    # -- values ---------------------------------------------------------
    def write_bool(self, value: bool) -> None:
        # Only used for bool *fields*, where the type nibble carries the value.
        raise ThriftError("write_bool is not used; encode bool in the field type")

    def write_i32(self, value: int) -> None:
        self._write_varint(_zigzag(int(value), 32))

    def write_i64(self, value: int) -> None:
        self._write_varint(_zigzag(int(value), 64))

    def write_binary(self, value: bytes) -> None:
        value = bytes(value)
        self._write_varint(len(value))
        self._out.extend(value)

    def write_string(self, value: str) -> None:
        self.write_binary(value.encode("utf-8"))

    def write_list_begin(self, etype: int, size: int) -> None:
        if size < 15:
            self._out.append((size << 4) | etype)
        else:
            self._out.append(0xF0 | etype)
            self._write_varint(size)

    def write_list_end(self) -> None:
        pass


class CompactReader:
    """Decoder mirroring :class:`CompactWriter`."""

    def __init__(self, data: bytes) -> None:
        self._data = bytes(data)
        self._pos = 0
        self._last: List[int] = []

    def _read_byte(self) -> int:
        if self._pos >= len(self._data):
            raise ThriftError("unexpected end of compact data")
        value = self._data[self._pos]
        self._pos += 1
        return value

    def _read_varint(self) -> int:
        shift = 0
        result = 0
        while True:
            byte = self._read_byte()
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result
            shift += 7
            if shift > 70:
                raise ThriftError("varint too long")

    def read_struct_begin(self) -> None:
        self._last.append(0)

    def read_struct_end(self) -> None:
        self._last.pop()

    def read_field_begin(self) -> Tuple[int, int]:
        byte = self._read_byte()
        if byte == CT_STOP:
            return CT_STOP, 0
        ftype = byte & 0x0F
        delta = byte >> 4
        if delta == 0:
            fid = _unzigzag(self._read_varint())
        else:
            fid = self._last[-1] + delta
        self._last[-1] = fid
        return ftype, fid

    def read_bool(self, ftype: int) -> bool:
        if ftype == CT_TRUE:
            return True
        if ftype == CT_FALSE:
            return False
        raise ThriftError(f"expected bool field type, got {ftype}")

    def read_i32(self) -> int:
        return _unzigzag(self._read_varint())

    def read_i64(self) -> int:
        return _unzigzag(self._read_varint())

    def read_binary(self) -> bytes:
        size = self._read_varint()
        end = self._pos + size
        if end > len(self._data):
            raise ThriftError("binary field overruns buffer")
        value = self._data[self._pos:end]
        self._pos = end
        return value

    def read_string(self) -> str:
        return self.read_binary().decode("utf-8")

    def read_list_begin(self) -> Tuple[int, int]:
        byte = self._read_byte()
        size = byte >> 4
        etype = byte & 0x0F
        if size == 15:
            size = self._read_varint()
        return size, etype

    def skip(self, ftype: int) -> None:
        """Skip a field value of ``ftype``."""
        if ftype in (CT_TRUE, CT_FALSE):
            return
        if ftype in (CT_BYTE,):
            self._read_byte()
        elif ftype in (CT_I16, CT_I32, CT_I64):
            self._read_varint()
        elif ftype == CT_DOUBLE:
            self._pos += 8
        elif ftype == CT_BINARY:
            self.read_binary()
        elif ftype in (CT_LIST, CT_SET):
            size, etype = self.read_list_begin()
            for _ in range(size):
                self.skip(etype)
        elif ftype == CT_STRUCT:
            self.read_struct_begin()
            while True:
                inner_type, _ = self.read_field_begin()
                if inner_type == CT_STOP:
                    break
                self.skip(inner_type)
            self.read_struct_end()
        elif ftype == CT_MAP:
            raise ThriftError("map skipping is not implemented")
        else:
            raise ThriftError(f"cannot skip unknown type {ftype}")


# ---------------------------------------------------------------------------
# Presence request-stream schemas
# ---------------------------------------------------------------------------

def encode_request_body(body: bytes) -> bytes:
    """``Payload{ request_body: RequestStreamBody{ body } }``."""
    w = CompactWriter()
    w.write_struct_begin()
    w.write_field_begin(CT_STRUCT, 2)          # Payload.request_body
    w.write_struct_begin()
    w.write_field_begin(CT_BINARY, 1)          # RequestStreamBody.body
    w.write_binary(body)
    w.write_field_stop()
    w.write_struct_end()
    w.write_field_stop()
    w.write_struct_end()
    return w.to_bytes()


def encode_amend(amendment: bytes, *, amendment_id: int | None = None) -> bytes:
    """``Payload{ amend: AmendStream{ amendment_id?, amendment } }``."""
    w = CompactWriter()
    w.write_struct_begin()
    w.write_field_begin(CT_STRUCT, 3)          # Payload.amend
    w.write_struct_begin()
    if amendment_id is not None:
        w.write_field_begin(CT_I64, 1)         # AmendStream.amendment_id
        w.write_i64(amendment_id)
    w.write_field_begin(CT_BINARY, 2)          # AmendStream.amendment
    w.write_binary(amendment)
    w.write_field_stop()
    w.write_struct_end()
    w.write_field_stop()
    w.write_struct_end()
    return w.to_bytes()


def encode_response_ack(response_id: int, ack: int = 200) -> bytes:
    """``Payload{ ack: StreamResponseAck{ response_id, ack } }``."""
    w = CompactWriter()
    w.write_struct_begin()
    w.write_field_begin(CT_STRUCT, 4)          # Payload.ack
    w.write_struct_begin()
    w.write_field_begin(CT_I64, 1)             # StreamResponseAck.response_id
    w.write_i64(response_id)
    w.write_field_begin(CT_I32, 2)             # StreamResponseAck.ack
    w.write_i32(ack)
    w.write_field_stop()
    w.write_struct_end()
    w.write_field_stop()
    w.write_struct_end()
    return w.to_bytes()


@dataclass
class StreamDelta:
    flow_status: int | None = None
    data: bytes | None = None
    amend_id: int | None = None
    amend_accepted: bool | None = None
    termination_reason: int | None = None
    termination_message: str | None = None
    retry_delay_ms: int | None = None
    log_message: str | None = None


@dataclass
class StreamResponse:
    response_id: int | None = None
    ack_level: int | None = None
    deltas: List[StreamDelta] = field(default_factory=list)


@dataclass
class DecodedPayload:
    response: StreamResponse | None = None
    pong_ping_id: int | None = None
    raw_kind: str | None = None


def _read_struct_fields(reader: CompactReader, handlers: Dict[int, Any]) -> None:
    reader.read_struct_begin()
    while True:
        ftype, fid = reader.read_field_begin()
        if ftype == CT_STOP:
            break
        handler = handlers.get(fid)
        if handler is None:
            reader.skip(ftype)
        else:
            handler(ftype, reader)
    reader.read_struct_end()


def _decode_response_data(reader: CompactReader) -> bytes:
    result = {"bytes": None, "metadata": None}

    def on_bytes(ftype, r):
        result["bytes"] = r.read_binary()

    def on_metadata(ftype, r):
        result["metadata"] = r.read_string()

    _read_struct_fields(reader, {1: on_bytes, 2: on_metadata})
    return result["bytes"] or b""


def _decode_amend_ack(reader: CompactReader) -> Tuple[int | None, bool | None]:
    result: Dict[str, Any] = {"id": None, "accepted": None}

    def on_id(ftype, r):
        result["id"] = r.read_i64()

    def on_accepted(ftype, r):
        result["accepted"] = r.read_bool(ftype)

    _read_struct_fields(reader, {1: on_id, 2: on_accepted})
    return result["id"], result["accepted"]


def _decode_termination(reader: CompactReader) -> Tuple[int | None, str | None, int | None]:
    result: Dict[str, Any] = {"reason": None, "message": None, "retry": None}

    def on_reason(ftype, r):
        result["reason"] = r.read_i32()

    def on_message(ftype, r):
        result["message"] = r.read_string()

    def on_retry(ftype, r):
        result["retry"] = r.read_i64()

    _read_struct_fields(reader, {1: on_reason, 2: on_message, 3: on_retry})
    return result["reason"], result["message"], result["retry"]


def _decode_delta(reader: CompactReader) -> StreamDelta:
    delta = StreamDelta()

    def on_flow(ftype, r):
        delta.flow_status = r.read_i32()

    def on_log(ftype, r):
        holder: Dict[str, Any] = {"message": None}
        _read_struct_fields(r, {1: lambda ft, rr: holder.__setitem__("message", rr.read_string())})
        delta.log_message = holder["message"]

    def on_data(ftype, r):
        delta.data = _decode_response_data(r)

    def on_termination(ftype, r):
        reason, message, retry = _decode_termination(r)
        delta.termination_reason = reason
        delta.termination_message = message
        delta.retry_delay_ms = retry

    def on_amend_ack(ftype, r):
        delta.amend_id, delta.amend_accepted = _decode_amend_ack(r)

    _read_struct_fields(
        reader,
        {1: on_flow, 2: on_log, 4: on_data, 5: on_termination, 6: on_amend_ack},
    )
    return delta


def _decode_response(reader: CompactReader) -> StreamResponse:
    response = StreamResponse()
    reader.read_struct_begin()
    while True:
        ftype, fid = reader.read_field_begin()
        if ftype == CT_STOP:
            break
        if fid == 1:
            response.response_id = reader.read_i64()
        elif fid == 2:
            size, _etype = reader.read_list_begin()
            for _ in range(size):
                response.deltas.append(_decode_delta(reader))
        elif fid == 3:
            response.ack_level = reader.read_i32()
        else:
            reader.skip(ftype)
    reader.read_struct_end()
    return response


def decode_payload(data: bytes) -> DecodedPayload:
    """Decode a ``Payload`` union returned by the server."""
    reader = CompactReader(data)
    out = DecodedPayload()
    reader.read_struct_begin()
    while True:
        ftype, fid = reader.read_field_begin()
        if ftype == CT_STOP:
            break
        if fid == 5:  # response
            out.response = _decode_response(reader)
            out.raw_kind = "response"
        elif fid == 7:  # pong
            holder: Dict[str, Any] = {"ping_id": None}
            _read_struct_fields(reader, {1: lambda ft, rr: holder.__setitem__("ping_id", rr.read_i64())})
            out.pong_ping_id = holder["ping_id"]
            out.raw_kind = "pong"
        else:
            reader.skip(ftype)
            out.raw_kind = out.raw_kind or f"field{fid}"
    reader.read_struct_end()
    return out
