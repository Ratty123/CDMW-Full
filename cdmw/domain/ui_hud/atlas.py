"""Sprite atlas definitions: `ui/xml/texture/*.xml` maps `textureid(name)` to a DDS crop.

Each atlas file is a list of root-less elements such as::

    <Texture Name="cd_challenges_icon_07" Filename="UI/texture/cd_challenges_00.dds"
             Type="Image" GetRect="1,1,70,70"/>

Attribute names vary in case across the shipped files (``Filename``/``FileName``,
``GetRect``/``Getrect``, ``Name``/``name``), so they are matched case-insensitively.
`<Animation>`/`<Frame>` lists and `<Cursor>` entries are recorded by name only. A
`<Texture>` without a name, file or four-integer rectangle is a problem, reported
with its line, never silently dropped. ``GetRect="-1,-1,-1,-1"`` (used for effect
textures referenced from the UI) means the whole texture. Entries inside
``<!-- -->`` comments are counted (`commented`) but are not sprites: the shipped
files hold 1,006 of them beside 25,384 live sprites (26,390 ``<Texture`` tags).

`texture_dds_path` maps the ``UI/texture/...`` file reference to the archive path the
Texture Editor opens (``ui/texture/...``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

__all__ = [
    "AtlasDocument",
    "AtlasSprite",
    "parse_atlas_xml",
    "sprite_index",
    "texture_dds_path",
    "textureid_names",
]

_TAG = re.compile(r"<(Texture|Animation|Cursor|Frame)\b([^>]*)>", re.I | re.S)
_ATTR = re.compile(r"([A-Za-z_][\w\-]*)\s*=\s*\"([^\"]*)\"")
_TEXTUREID = re.compile(r"textureid\(\s*([^)\s]+)\s*\)", re.I)


@dataclass(frozen=True, slots=True)
class AtlasSprite:
    name: str
    filename: str
    rect: tuple[int, int, int, int]
    atlas: str
    kind: str = "Image"
    platform: str = ""
    line: int = 0

    @property
    def dds_path(self) -> str:
        return texture_dds_path(self.filename)

    @property
    def whole_texture(self) -> bool:
        return self.rect == (-1, -1, -1, -1)


@dataclass(slots=True)
class AtlasDocument:
    path: str
    sprites: list[AtlasSprite] = field(default_factory=list)
    animations: list[str] = field(default_factory=list)
    cursors: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    commented: int = 0

    @property
    def textures(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(sprite.dds_path for sprite in self.sprites))


def texture_dds_path(filename: str) -> str:
    """``UI/texture/x.dds`` -> ``ui/texture/x.dds`` (normalised slashes, lower case)."""

    return str(filename or "").replace("\\", "/").strip().strip("/").lower()


def _attributes(text: str) -> dict[str, str]:
    return {name.lower(): value for name, value in _ATTR.findall(text)}


def parse_atlas_xml(path: str, text: str) -> AtlasDocument:
    document = AtlasDocument(str(path))
    for comment in re.findall(r"<!--.*?-->", text, flags=re.S):
        document.commented += len(re.findall(r"<Texture\b", comment, flags=re.I))
    stripped = re.sub(r"<!--.*?-->", lambda match: "\n" * match.group(0).count("\n"), text, flags=re.S)
    for match in _TAG.finditer(stripped):
        tag = match.group(1).lower()
        attrs = _attributes(match.group(2))
        line = stripped.count("\n", 0, match.start()) + 1
        if tag == "animation":
            document.animations.append(attrs.get("name", ""))
            continue
        if tag == "cursor":
            document.cursors.append(attrs.get("name", ""))
            continue
        if tag == "frame":
            continue
        name = attrs.get("name", "")
        filename = attrs.get("filename", "")
        rect_text = attrs.get("getrect", "")
        try:
            rect = tuple(int(part.strip()) for part in rect_text.split(","))
        except ValueError:
            rect = ()
        whole = rect == (-1, -1, -1, -1)
        if not name or not filename or len(rect) != 4 or (not whole and any(value < 0 for value in rect)):
            document.problems.append(f"line {line}: a <Texture> without a name, file or x,y,w,h rectangle")
            continue
        document.sprites.append(AtlasSprite(name, filename, rect, document.path, attrs.get("type", "Image"),
                                            attrs.get("platform", ""), line))
    return document


def sprite_index(documents: Iterable[AtlasDocument]) -> dict[str, AtlasSprite]:
    """Sprites by name (case-insensitive); the first definition of a name wins."""

    index: dict[str, AtlasSprite] = {}
    for document in documents:
        for sprite in document.sprites:
            index.setdefault(sprite.name.lower(), sprite)
    return index


def textureid_names(css_text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_TEXTUREID.findall(str(css_text or ""))))


def find_sprite(index: dict[str, AtlasSprite], name: str) -> Optional[AtlasSprite]:
    return index.get(str(name or "").lower())
