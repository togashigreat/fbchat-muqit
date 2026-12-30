"""Strict waBinary node encoding using the vendored token tables."""
from __future__ import annotations

from .node import JID, Node
from .tokens import (
    ADJID, BINARY8, BINARY20, BINARY32, DICTIONARY, DOUBLE_BYTE_TOKENS,
    DOUBLE_INDEX, FBJID, HEX8, INTEROP_JID, JID_PAIR, LIST8, LIST16,
    LIST_EMPTY, NIBBLE8, SINGLE_BYTE_TOKENS, SINGLE_INDEX,
)


class BinaryCodecError(ValueError):
    """Invalid or incomplete binary node."""


class _Encoder:
    def __init__(self) -> None:
        self.out = bytearray(b"\x00")

    def list_start(self, size: int) -> None:
        if size == 0:
            self.out.append(LIST_EMPTY)
        elif size < 256:
            self.out.extend((LIST8, size))
        elif size < 65536:
            self.out.append(LIST16)
            self.out.extend(size.to_bytes(2, "big"))
        else:
            raise BinaryCodecError("list too long")

    def bytes(self, data: bytes) -> None:
        size = len(data)
        if size < 256:
            self.out.extend((BINARY8, size))
        elif size < (1 << 20):
            self.out.extend((BINARY20, (size >> 16) & 15, (size >> 8) & 255, size & 255))
        elif size < (1 << 31):
            self.out.append(BINARY32)
            self.out.extend(size.to_bytes(4, "big"))
        else:
            raise BinaryCodecError("value too long")
        self.out.extend(data)

    def string(self, value: str) -> None:
        if value in SINGLE_INDEX:
            self.out.append(SINGLE_INDEX[value])
        elif value in DOUBLE_INDEX:
            dictionary, index = DOUBLE_INDEX[value]
            self.out.extend((DICTIONARY[dictionary], index))
        elif len(value) <= 254 and all(c in "0123456789-." for c in value):
            self.packed(value, NIBBLE8)
        elif len(value) <= 254 and all(c in "0123456789ABCDEF" for c in value):
            self.packed(value, HEX8)
        else:
            self.bytes(value.encode("utf-8"))

    def packed(self, value: str, tag: int) -> None:
        self.out.extend((tag, (len(value) + 1) // 2 | (128 if len(value) & 1 else 0)))
        for i in range(0, len(value), 2):
            def nibble(char: str) -> int:
                if "0" <= char <= "9":
                    return ord(char) - 48
                if tag == NIBBLE8 and char in "-.":
                    return 10 if char == "-" else 11
                if tag == HEX8 and "A" <= char <= "F":
                    return ord(char) - 55
                raise BinaryCodecError("invalid packed character")

            self.out.append(nibble(value[i]) << 4 | (nibble(value[i + 1]) if i + 1 < len(value) else 15))

    def jid(self, jid: JID) -> None:
        if (jid.server in ("s.whatsapp.net", "lid") and jid.device > 0) or jid.server in ("hosted", "hosted.lid"):
            agent = {"s.whatsapp.net": 0, "lid": 1, "hosted": 128, "hosted.lid": 129}[jid.server]
            if jid.server == "s.whatsapp.net":
                agent = jid.agent
            if not 0 <= jid.device <= 255 or not 0 <= agent <= 255:
                raise BinaryCodecError("ADJID device or agent out of range")
            self.out.extend((ADJID, agent, jid.device))
            self.string(jid.user)
        elif jid.server in ("msgr", "interop"):
            if not 0 <= jid.device <= 65535 or not 0 <= jid.integrator <= 65535:
                raise BinaryCodecError("JID device or integrator out of range")
            self.out.append(FBJID if jid.server == "msgr" else INTEROP_JID)
            self.string(jid.user)
            self.out.extend(jid.device.to_bytes(2, "big"))
            if jid.server == "interop":
                self.out.extend(jid.integrator.to_bytes(2, "big"))
            self.string(jid.server)
        else:
            self.out.append(JID_PAIR)
            self.value(jid.user if jid.user else None)
            self.string(jid.server)

    def value(self, value: object) -> None:
        if value is None:
            self.out.append(LIST_EMPTY)
        elif isinstance(value, JID):
            self.jid(value)
        elif isinstance(value, list):
            self.list_start(len(value))
            for node in value:
                self.node(node)
        elif isinstance(value, bytes):
            self.bytes(value)
        elif isinstance(value, bool):
            self.string("true" if value else "false")
        elif isinstance(value, int):
            self.string(str(value))
        elif isinstance(value, str):
            self.string(value)
        else:
            raise BinaryCodecError(f"unsupported binary value: {type(value)!r}")

    def node(self, node: Node) -> None:
        if not isinstance(node, Node):
            raise BinaryCodecError("expected Node")
        if node.tag == "0":
            self.out.extend((LIST8, LIST_EMPTY))
            return
        attrs = [(key, value) for key, value in node.attrs.items() if value is not None and value != ""]
        self.list_start(1 + 2 * len(attrs) + (node.content is not None))
        self.string(node.tag)
        for key, value in attrs:
            self.string(key)
            self.value(value)
        if node.content is not None:
            self.value(node.content)


class _Decoder:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.index = 0

    def take(self, length: int) -> bytes:
        if length < 0 or self.index + length > len(self.data):
            raise BinaryCodecError("truncated binary node")
        data = self.data[self.index:self.index + length]
        self.index += length
        return data

    def byte(self) -> int:
        return self.take(1)[0]

    def list_size(self, tag: int) -> int:
        if tag == LIST_EMPTY:
            return 0
        if tag == LIST8:
            return self.byte()
        if tag == LIST16:
            return int.from_bytes(self.take(2), "big")
        raise BinaryCodecError("invalid list token")

    def packed(self, tag: int) -> str:
        length = self.byte()
        count, odd = length & 127, bool(length & 128)
        if odd and not count:
            raise BinaryCodecError("invalid packed length")
        data = self.take(count)
        chars = []
        for i, byte in enumerate(data):
            for position, nibble in enumerate((byte >> 4, byte & 15)):
                if odd and i == count - 1 and position == 1:
                    if nibble != 15:
                        raise BinaryCodecError("invalid packed padding")
                    break
                if nibble < 10:
                    chars.append(chr(48 + nibble))
                elif tag == NIBBLE8 and nibble in (10, 11):
                    chars.append("-" if nibble == 10 else ".")
                elif tag == HEX8 and nibble < 16:
                    chars.append(chr(55 + nibble))
                else:
                    raise BinaryCodecError("invalid packed nibble")
        return "".join(chars)

    def value(self, as_string: bool = False) -> object:
        tag = self.byte()
        if tag == LIST_EMPTY:
            return None
        if tag in (LIST8, LIST16):
            return [self.node() for _ in range(self.list_size(tag))]
        if tag in (BINARY8, BINARY20, BINARY32):
            length_bytes = {BINARY8: 1, BINARY20: 3, BINARY32: 4}[tag]
            raw_length = self.take(length_bytes)
            if tag == BINARY20 and raw_length[0] & 0xF0:
                raise BinaryCodecError("invalid binary20 length")
            length = int.from_bytes(raw_length, "big")
            data = self.take(length)
            if as_string:
                try:
                    return data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise BinaryCodecError("invalid UTF-8 string") from exc
            return data
        if tag in (NIBBLE8, HEX8):
            return self.packed(tag)
        if 1 <= tag < len(SINGLE_BYTE_TOKENS):
            return SINGLE_BYTE_TOKENS[tag]
        if tag in DICTIONARY:
            dictionary = tag - DICTIONARY[0]
            index = self.byte()
            try:
                return DOUBLE_BYTE_TOKENS[dictionary][index]
            except IndexError as exc:
                raise BinaryCodecError("invalid dictionary index") from exc
        if tag == JID_PAIR:
            user, server = self.value(True), self.value(True)
            if not isinstance(server, str) or not isinstance(user, (str, type(None))):
                raise BinaryCodecError("invalid JID pair")
            return JID(user or "", server)
        if tag in (FBJID, INTEROP_JID):
            user = self.value(True)
            device = int.from_bytes(self.take(2), "big")
            integrator = int.from_bytes(self.take(2), "big") if tag == INTEROP_JID else 0
            server = self.value(True)
            if not isinstance(user, str) or server != ("msgr" if tag == FBJID else "interop"):
                raise BinaryCodecError("invalid FB/interop JID")
            return JID(user, server, device, integrator)
        if tag == ADJID:
            agent, device = self.byte(), self.byte()
            user = self.value(True)
            if not isinstance(user, str):
                raise BinaryCodecError("invalid ADJID")
            servers = {0: "s.whatsapp.net", 1: "lid", 128: "hosted", 129: "hosted.lid"}
            return JID(user, servers.get(agent, "s.whatsapp.net"), device, agent=0 if agent in servers else agent)
        raise BinaryCodecError(f"invalid token {tag}")

    def node(self) -> Node:
        length = self.list_size(self.byte())
        if length == 0:
            raise BinaryCodecError("invalid empty node")
        tag = self.value(True)
        if not isinstance(tag, str) or not tag:
            raise BinaryCodecError("non-string node tag")
        attrs = {}
        for _ in range((length - 1) // 2):
            key = self.value(True)
            if not isinstance(key, str):
                raise BinaryCodecError("non-string attribute key")
            if key in attrs:
                raise BinaryCodecError("duplicate attribute")
            attrs[key] = self.value(True)
        content = self.value() if length % 2 == 0 else None
        return Node(tag, attrs, content)


def encode(node: Node) -> bytes:
    encoder = _Encoder()
    encoder.node(node)
    return bytes(encoder.out)


def decode(data: bytes) -> Node:
    """Decode a self-contained frame produced by :func:`encode`.

    ``encode`` prepends one ``0x00`` byte, which is both this codec's frame
    prefix and the uncompressed flag byte on the wire (the reference's
    ``Marshal`` writes the same byte).  It is consumed here.
    """
    if not isinstance(data, bytes) or not data or data[0] != 0:
        raise BinaryCodecError("missing document marker")
    return decode_node(data[1:])


def decode_node(data: bytes) -> Node:
    """Decode a bare node encoding with no leading frame byte.

    This is the shape a decrypted transport payload has *after*
    :func:`fbchat_muqit.e2ee.transport.unpack.unpack` has removed the flag byte,
    and is what the reference feeds to ``Unmarshal``.  Use :func:`decode` for
    the ``encode``/``decode`` round trip.
    """
    if not isinstance(data, bytes) or not data:
        raise BinaryCodecError("empty binary node")
    decoder = _Decoder(data)
    node = decoder.node()
    if decoder.index != len(decoder.data):
        raise BinaryCodecError("trailing bytes")
    return node
