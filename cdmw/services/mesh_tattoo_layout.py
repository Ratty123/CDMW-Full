"""Where the game's tattoo sheet lies on a character's body or head.

The game draws one tattoo texture over the whole body: torso with the feet, neck and
shoulders, and hands. It reads that texture with the skin's second UV set, a pair of half
floats at bytes 12 to 15 of the 40-byte PAC vertex. On the torso the second set equals the
first; on the neck and hand parts it places them in the free corners of the torso's sheet. A
face tattoo is its own texture, read with the head's ordinary UVs.

``write_tattoo_layout`` gives the Mesh Editor helper that second set for the opened mesh,
as ``tattoo/layout.bin`` in the session folder. The helper's Tattoos tool is offered only
when the file is there.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

from cdmw.core.filesystem import filesystem_path

TATTOO_DIRNAME = "tattoo"
LAYOUT_FILENAME = "layout.bin"
BODY, FACE = "body", "face"
_KIND_CODES = {BODY: 0, FACE: 1}
_MAGIC = b"CDTA"
_VERSION = 1
_PAC_STRIDE = 40
_SHEET_UV_OFFSET = 12
#: The files the helper and this module write in the folder (``is_tattoo_file`` there).
_FILE_RE = re.compile(r"(?:layout\.bin|project\.json(?:\.tmp)?|(?:sheet|icon|design)-[0-9]{1,9}\.png)\Z")
_MAX_FILES = 4096
_MAX_FILE_BYTES = 1 << 30
#: The part of the sheet a body's neck lies in, with room for other bodies.
_NECK_BOX = (0.0, 0.55, 0.36, 1.0)


class TattooLayoutError(ValueError):
    """The session's tattoo folder holds something this tool does not write."""


@dataclass(frozen=True, slots=True)
class TattooPart:
    submesh: int
    sheet_uvs: np.ndarray  # (vertices, 2) float32


@dataclass(frozen=True, slots=True)
class TattooLayout:
    kind: str
    parts: tuple[TattooPart, ...]


def _names(part: object) -> str:
    return f"{getattr(part, 'name', '') or ''} {getattr(part, 'material', '') or ''}".lower()


def _is_nude(part: object) -> bool:
    return "nude" in _names(part)


def _is_head_skin(part: object) -> bool:
    names = _names(part)
    return "_head_" in names and not any(
        word in names for word in ("eye", "lash", "brow", "teeth", "tooth", "tongue", "hair", "beard"))


def _second_uvs(part: object, data: bytes) -> np.ndarray | None:
    """The part's second UV set in its vertex order, or None when it cannot be read."""

    offsets = np.asarray(tuple(getattr(part, "source_vertex_offsets", ()) or ()), dtype=np.int64)
    vertices = tuple(getattr(part, "vertices", ()) or ())
    if (int(getattr(part, "source_vertex_stride", 0) or 0) != _PAC_STRIDE or not vertices
            or offsets.shape != (len(vertices),) or offsets.min() < 0
            or offsets.max() + _PAC_STRIDE > len(data)):
        return None
    raw = np.frombuffer(data, dtype=np.uint8)
    pairs = raw[offsets[:, None] + np.arange(_SHEET_UV_OFFSET, _SHEET_UV_OFFSET + 4)]
    uvs = np.ascontiguousarray(pairs).view("<f2").astype(np.float32)
    return uvs if np.isfinite(uvs).all() and np.abs(uvs).max() <= 4.0 else None


def _first_uvs(part: object) -> np.ndarray | None:
    uvs = np.asarray(tuple(getattr(part, "uvs", ()) or ()), dtype=np.float32)
    count = len(tuple(getattr(part, "vertices", ()) or ()))
    return uvs if count and uvs.shape == (count, 2) and np.isfinite(uvs).all() else None


def _in_neck_box(uvs: np.ndarray) -> bool:
    low_u, low_v, high_u, high_v = _NECK_BOX
    return bool(uvs[:, 0].min() >= low_u and uvs[:, 0].max() <= high_u
                and uvs[:, 1].min() >= low_v and uvs[:, 1].max() <= high_v)


def read_tattoo_layout(parts: Sequence[object], data: bytes) -> TattooLayout | None:
    """The tattoo parts of a PAC's LOD 0, or None when the game draws no tattoo on it."""

    found: list[TattooPart] = []
    body = any(_is_nude(part) for part in parts)
    for index, part in enumerate(parts):
        if body:
            if not _is_nude(part) and not _is_head_skin(part):
                continue
            uvs = _second_uvs(part, data)
            if uvs is None or np.ptp(uvs, axis=0).min() <= 1e-3:
                continue
            if not _is_nude(part) and not _in_neck_box(uvs):
                continue
        else:
            if not _is_head_skin(part):
                continue
            uvs = _first_uvs(part)
            if uvs is None:
                continue
        found.append(TattooPart(index, uvs))
    return TattooLayout(BODY if body else FACE, tuple(found)) if found else None


def tattoo_layout_bytes(layout: TattooLayout) -> bytes:
    chunks = [_MAGIC, struct.pack("<III", _VERSION, _KIND_CODES[layout.kind], len(layout.parts))]
    for part in layout.parts:
        chunks.append(struct.pack("<II", part.submesh, len(part.sheet_uvs)))
        chunks.append(np.ascontiguousarray(part.sheet_uvs, dtype="<f4").tobytes())
    return b"".join(chunks)


def write_tattoo_layout(root: Path, parts: Sequence[object], data: bytes) -> TattooLayout | None:
    layout = read_tattoo_layout(parts, data)
    if layout is None:
        return None
    folder = filesystem_path(Path(root) / TATTOO_DIRNAME)
    folder.mkdir(exist_ok=True)
    (folder / LAYOUT_FILENAME).write_bytes(tattoo_layout_bytes(layout))
    return layout


def validate_session_entry(item: Path) -> int | None:
    """The entry count of the tattoo folder in a Mesh Editor session, checked to hold only
    the names the tool writes; None when ``item`` is another folder."""

    folder = filesystem_path(item)
    if folder.name != TATTOO_DIRNAME or folder.is_symlink() or not folder.is_dir():
        return None
    count = 0
    for child in folder.iterdir():
        count += 1
        if (count > _MAX_FILES or child.is_symlink() or not child.is_file()
                or _FILE_RE.fullmatch(child.name) is None or child.stat().st_size > _MAX_FILE_BYTES):
            raise TattooLayoutError(f"Unexpected tattoo entry: {child.name}")
    return count


__all__ = ["BODY", "FACE", "LAYOUT_FILENAME", "TATTOO_DIRNAME", "TattooLayout", "TattooLayoutError", "TattooPart",
           "read_tattoo_layout", "tattoo_layout_bytes", "validate_session_entry", "write_tattoo_layout"]
