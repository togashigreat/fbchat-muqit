"""Sticker pack catalog models and GraphQL response parsing."""

from __future__ import annotations

from typing import Any, List, Optional

import msgspec
from msgspec import Struct, field

from ..exception.errors import ParsingError
from .attachment import Image


class Sticker(Struct, frozen=True, eq=True):
    """One sticker entry returned by ``fetch_sticker_pack()``."""

    id: str
    """The sticker id."""
    label: str = ""
    """The searchable label/words for this sticker."""
    accessibility_label: str = ""
    """Alt text supplied for this sticker."""
    sticker_type: Optional[str] = None
    """Server sticker type, for example ``"REGULAR"``."""
    image: Optional[Image] = None
    """Static or preview image of the sticker."""
    animated_image: Optional[Image] = None
    """Animated image of the sticker, when it is animated."""
    sprite_image: Optional[Image] = None
    """Sprite sheet for the animated sticker, when present."""
    frame_count: int = 0
    """Number of frames in the animated sticker."""
    frame_rate: int = 0
    """Animation frame rate reported by the server."""
    frames_per_row: int = 0
    """Sprite sheet frames per row."""
    frames_per_column: int = 0
    """Sprite sheet frames per column."""
    animated: bool = False
    """True when the sticker is animated."""
    pack_id: Optional[str] = None
    """Id of the sticker pack this sticker belongs to."""
    pack_name: Optional[str] = None
    """Name of the sticker pack this sticker belongs to."""

    @property
    def url(self) -> str:
        """URL of the sticker's image, when one was returned."""
        return self.image.url if self.image is not None else ""

    @property
    def width(self) -> int:
        """Width of the returned sticker image."""
        return self.image.width if self.image is not None else 0

    @property
    def height(self) -> int:
        """Height of the returned sticker image."""
        return self.image.height if self.image is not None else 0


class StickerPack(Struct, frozen=True, eq=True):
    """A sticker pack and its stickers returned by ``fetch_sticker_pack()``."""

    id: str
    """Id of the sticker pack."""
    name: str = ""
    """Display name of the sticker pack, when supplied by the server."""
    stickers: List[Sticker] = field(default_factory=list)
    """Stickers in the pack."""
    has_next_page: bool = False
    """Whether the GraphQL response reported another page."""
    end_cursor: Optional[str] = None
    """Pagination cursor from the response, when present."""


class _StickerPackRef(Struct, frozen=True):
    id: Optional[str] = None
    name: Optional[str] = None


class _RawSticker(Struct, frozen=True):
    id: str
    accessibility_label: Optional[str] = None
    sticker_type: Optional[str] = None
    animated_image: Optional[Image] = None
    image: Optional[Image] = None
    frame_count: Optional[int] = None
    frame_rate: Optional[int] = None
    frames_per_column: Optional[int] = None
    frames_per_row: Optional[int] = None
    label: Optional[str] = None
    pack: Optional[_StickerPackRef] = None
    sprite_image: Optional[Image] = None


class _RawStickerEdge(Struct, frozen=True):
    node: _RawSticker
    cursor: Optional[str] = None


class _RawPageInfo(Struct, frozen=True):
    end_cursor: Optional[str] = None
    has_next_page: Optional[bool] = None


class _RawStickerConnection(Struct, frozen=True):
    edges: List[_RawStickerEdge] = field(default_factory=list)
    page_info: Optional[_RawPageInfo] = None


class _RawStickerPack(Struct, frozen=True):
    id: str
    stickers: Optional[_RawStickerConnection] = None


class _RawStickerPackData(Struct, frozen=True):
    sticker_pack: Optional[_RawStickerPack] = None


class _StickerPackRoot(Struct, frozen=True):
    data: Optional[_RawStickerPackData] = None


def parse_sticker_pack(payload: Any) -> Optional[StickerPack]:
    """Parse a ``CometStickerPickerPackContentRootQuery`` response.

    Returns ``None`` when the server reports no sticker pack (for example an
    unknown pack id), and raises :class:`ParsingError` for malformed JSON or
    an unexpected response shape.
    """
    try:
        if isinstance(payload, (dict, list)):
            decoded = msgspec.convert(payload, type=_StickerPackRoot, strict=False)
        else:
            decoded = msgspec.json.decode(
                payload, type=_StickerPackRoot, strict=False
            )
    except (msgspec.DecodeError, msgspec.ValidationError) as exc:
        raise ParsingError(
            "Failed to parse sticker pack response", original_exception=exc
        ) from exc

    root = decoded.data
    if root is None or root.sticker_pack is None:
        return None

    raw_pack = root.sticker_pack
    connection = raw_pack.stickers
    edges = connection.edges if connection is not None else []
    page_info = connection.page_info if connection is not None else None

    pack_name = ""
    stickers: List[Sticker] = []
    for edge in edges:
        raw = edge.node
        pack_id = raw.pack.id if raw.pack is not None else None
        pack_name_for_sticker = raw.pack.name if raw.pack is not None else None
        if pack_name_for_sticker and not pack_name:
            pack_name = pack_name_for_sticker
        frame_count = raw.frame_count or 0
        stickers.append(
            Sticker(
                id=raw.id,
                label=raw.label or "",
                accessibility_label=raw.accessibility_label or "",
                sticker_type=raw.sticker_type,
                image=raw.image,
                animated_image=raw.animated_image,
                sprite_image=raw.sprite_image,
                frame_count=frame_count,
                frame_rate=raw.frame_rate or 0,
                frames_per_row=raw.frames_per_row or 0,
                frames_per_column=raw.frames_per_column or 0,
                animated=bool(
                    raw.animated_image is not None or frame_count > 1
                ),
                pack_id=pack_id,
                pack_name=pack_name_for_sticker,
            )
        )

    return StickerPack(
        id=raw_pack.id,
        name=pack_name,
        stickers=stickers,
        has_next_page=bool(page_info.has_next_page) if page_info is not None else False,
        end_cursor=page_info.end_cursor if page_info is not None else None,
    )
