"""Hand-written UI fixtures for the UI & HUD Studio tests (no game files).

`FakeUiIndex` stands in for `cdmw.services.ui_hud_index.UiHudIndex`: an in-memory
map of game path to bytes with the same family properties. `make_font` builds a
minimal TrueType file (cmap format 12, name, maxp, head) mapping the given code
point ranges; `make_cursor` builds a one-frame RIFF ACON cursor.
"""

from __future__ import annotations

import struct
from pathlib import PurePosixPath
from typing import Iterable, Mapping

from cdmw.domain.ui_hud.quick_tweaks import FONT_FILE, SAFE_ZONE_FILE, TWEAK_TARGETS

BOM = "﻿"


def _css(text: str) -> bytes:
    return (BOM + text.replace("\n", "\r\n")).encode("utf-8")


def hud_stylesheets() -> dict[str, bytes]:
    files: dict[str, list[str]] = {}
    positions = {
        ".minimap-hud": "position: absolute; bottom: 35px; left: 50px; width: 200px; height: 200px;",
        "#QuestHudWrap": "position: absolute; left: 44px; bottom: 370px; display: flex;",
        ".status-gauge-container": "position: absolute; width: 200px; height: 200px; left: 0px; bottom: 0px;",
        ".quickslot-item-list-section": "position: absolute; top: 50%; left: 50%; width: auto; height: 600px; "
                                        "translate-x: -50%; translate-y: -50%;",
        ".crosshair-circle-wrap": "position: absolute; top: 50%; left: 50%; width: 154px; height: 154px;",
        ".boss-tag-wrap": "position: absolute; width: 600px; top: 45px; left: 50%; translate-x: -50%; height: 50px;",
        "#PlayGuideHudWrap": "top: 23px; left: 10px; position: absolute; width: 650px; height: auto;",
    }
    for target in TWEAK_TARGETS:
        files.setdefault(target.file, ["/* 테스트 */"]).append(f"{target.selector} {{ {positions[target.selector]} }}")
    files[FONT_FILE] = [
        ".font-title-main { font-size: 32px; font-family: Basefont; color: #f6f0f0; }",
        ".font-text-main\t\t{ font-size: 24px; font-family: Basefont; color: #f6f0f0; }",
        ".font-text-21-yellow { font-size: 21px; font-family: Basefont; color: #ffd292; }",
    ]
    files[SAFE_ZONE_FILE] = [
        "!none { display: none; }",
        ".ui-view-max-size { position: absolute; width: 100%; max-width: 3000px; height: 100%; }",
        ".ui-view-max-size-21-9 { position: absolute; width: 100%; max-width: 2520px; max-height: 1080px; }",
        ".ui-scale-left-bot { transform-origin: 0% 100%; }",
        "@material-param preset-x\n{\n\t_originalMaskRatio: float, 0.000000;\n}",
        "@keyframes pulse\n{\n\t0% {opacity: 0;}\n\t100% {opacity: 1;}\n}",
    ]
    return {path: _css("\n".join(lines) + "\n") for path, lines in files.items()}


def _table_checksum(data: bytes) -> int:
    padded = data + b"\0" * (-len(data) % 4)
    return sum(struct.unpack(f">{len(padded) // 4}I", padded)) & 0xFFFFFFFF


def make_font(ranges: Iterable[tuple[int, int]], family: str = "Test Sans") -> bytes:
    ranges = list(ranges)
    groups = b"".join(struct.pack(">III", start, end, 1) for start, end in ranges)
    sub = struct.pack(">HHIII", 12, 0, 16 + len(groups), 0, len(ranges)) + groups
    cmap = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 10, 12) + sub
    encoded = family.encode("utf-16-be")
    name = struct.pack(">HHH", 0, 1, 18) + struct.pack(">6H", 3, 1, 0x409, 1, len(encoded), 0) + encoded
    glyphs = sum(end - start + 1 for start, end in ranges) + 1
    maxp = struct.pack(">IH", 0x00005000, min(glyphs, 0xFFFF))
    head = bytearray(54)
    struct.pack_into(">I", head, 0, 0x00010000)
    struct.pack_into(">I", head, 12, 0x5F0F3CF5)
    struct.pack_into(">H", head, 18, 1000)
    tables = {b"cmap": cmap, b"head": bytes(head), b"maxp": maxp, b"name": name}
    count = len(tables)
    offset = 12 + 16 * count
    directory = b""
    body = b""
    for tag in sorted(tables):
        data = tables[tag]
        directory += struct.pack(">4sIII", tag, _table_checksum(data), offset + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    header = struct.pack(">IHHHH", 0x00010000, count, 0, 0, 0)
    return header + directory + body


def make_cursor(width: int = 32, height: int = 32) -> bytes:
    anih = struct.pack("<9I", 36, 1, 1, width, height, 32, 1, 10, 1)
    icon = b"\0\0\2\0\1\0" + bytes([width % 256, height % 256]) + b"\0" * 8
    frames = b"fram" + struct.pack("<4sI", b"icon", len(icon)) + icon
    chunks = struct.pack("<4sI", b"anih", len(anih)) + anih + struct.pack("<4sI", b"LIST", len(frames)) + frames
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"ACON" + chunks


ATLAS = (
    '﻿<Texture Name="cd_icon_a" Filename="UI/texture/cd_test_00.dds" Type="Image" GetRect="1,1,70,70"/>\r\n'
    '<Texture name="cd_icon_b" FileName="UI/texture/cd_test_00.dds" Type="image" Getrect="73,1,10,12"/>\r\n'
    '<!-- <Texture Name="commented" Filename="x.dds" GetRect="0,0,1,1"/> -->\r\n'
    '<Texture Name="broken" Filename="UI/texture/cd_test_00.dds" GetRect="1,2,3"/>\r\n'
    '<Animation Name="gaugeAnimation" size="1024, 256">\r\n\t<Frame Texturename="cd_icon_a" Time="1.0" />\r\n'
    '</Animation>\r\n'
)


class FakeUiIndex:
    def __init__(self, files: Mapping[str, bytes]):
        self.files = {str(path).lower(): bytes(data) for path, data in files.items()}
        self.reads: list[str] = []

    def has(self, path: str) -> bool:
        return str(path).replace("\\", "/").lower() in self.files

    def read(self, path: str) -> bytes:
        key = str(path).replace("\\", "/").lower()
        self.reads.append(key)
        if key not in self.files:
            raise FileNotFoundError(key)
        return self.files[key]

    def try_read(self, path: str):
        return self.files.get(str(path).replace("\\", "/").lower())

    def _paths(self, suffix: str, root: str = "") -> tuple[str, ...]:
        return tuple(sorted(p for p in self.files if p.endswith(suffix) and p.startswith(root)))

    @property
    def css_paths(self):
        return self._paths(".css", "ui/xml/")

    @property
    def uibinary_paths(self):
        return self._paths(".uibinary", "ui/bin__/")

    @property
    def html_paths(self):
        return tuple(sorted(self._paths(".html", "ui/xml/") + self._paths(".thtml", "ui/xml/")))

    @property
    def atlas_paths(self):
        return self._paths(".xml", "ui/xml/texture/")

    @property
    def font_paths(self):
        return tuple(p for p in self._paths(".ttf", "ui/fonts/") if PurePosixPath(p).parent.as_posix() == "ui/fonts")

    @property
    def cursor_paths(self):
        return self._paths(".ani")


def fake_game_files() -> dict[str, bytes]:
    files = hud_stylesheets()
    files["ui/fonts/basefont_kor.ttf"] = make_font([(0x20, 0x7E), (0xAC00, 0xAC00 + 400)], "Shipped Korean")
    files["ui/fonts/basefont_eng.ttf"] = make_font([(0x20, 0x7E), (0xA0, 0xFF)], "Shipped English")
    files["ui/cursor/cd_common_mouse_cursor_normal.ani"] = make_cursor()
    files["ui/xml/texture/cd_test_00.xml"] = ATLAS.encode("utf-8")
    files["ui/texture/cd_test_00.dds"] = b"DDS " + b"\0" * 124
    return files
