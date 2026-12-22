"""Find and rebuild the thinned lower LODs that CDMW wrote before 0.12.0-alpha.6.

Those versions had no way to simplify a mesh, so a rebuilt part got every Nth
triangle of its full model at each lower LOD. The surface falls apart into loose
triangles as the camera moves away. The damage survives a later reshape of the
part, because a reshape keeps the lower LODs stored in the file.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from .mesh_pac_builder import (
    _assemble_pac_sections, _original_pac_lod_records, _require_pac_rebuild_reads_back_lod0,
)
from .mesh_parser import (
    _find_pac_descriptors, _pac_lod0_section_index, _parse_par_sections, _validated_pac_descriptor_prefix,
)

_RECORD = 40
#: Position and UV. A reshape after the damage moves every position but keeps the UVs, and the reverse.
_LANES = ((0, 6), (8, 12))
#: Below this many triangles the numbering alone proves little, so position and UV must agree too.
_FEW_TRIANGLES = 8


@dataclass(frozen=True, slots=True)
class PacLodCount:
    """One part at one stored LOD."""

    part: int
    name: str
    lod: int
    vertices: int
    triangles: int
    #: Loose triangles left by an old CDMW version.
    broken: bool


@dataclass(frozen=True, slots=True)
class _Layout:
    descriptors: list
    sections: dict
    lod_count: int
    lod0_section: int
    records: dict[int, list[tuple[bytes, bytes]]]


def _layout(data: bytes) -> _Layout | None:
    """Every part's stored records, or None when the file has no lower LODs. Raises ValueError when unreadable."""
    try:
        return _read_layout(data)
    except (struct.error, IndexError) as exc:
        raise ValueError("The PAC is cut short, so its LODs cannot be read.") from exc


def _read_layout(data: bytes) -> _Layout | None:
    if data[:4] != b"PAR ":
        raise ValueError("Only a PAC mesh has LODs to check.")
    rows = _parse_par_sections(data)
    sections = {row["index"]: row for row in rows}
    head = sections.get(0)
    if head is None or head["size"] < 5:
        raise ValueError("The PAC has no readable part list.")
    count = data[head["offset"] + 4]
    if count == 1:
        return None
    if not 2 <= count <= 4:
        raise ValueError(f"The PAC declares {count} LODs, which CDMW cannot check.")
    descriptors = _validated_pac_descriptor_prefix(
        _find_pac_descriptors(data, head["offset"], head["size"], count), rows, lod_count=count)
    if not descriptors:
        raise ValueError("The PAC has no readable part list.")
    records = _original_pac_lod_records(data, descriptors, sections, count, range(len(descriptors)))
    return _Layout(descriptors, sections, count, _pac_lod0_section_index(rows, count), records)


def _is_thinned(full: tuple[bytes, bytes], reduced: tuple[bytes, bytes]) -> bool:
    """True when ``reduced`` is every Nth triangle of ``full``, with its vertices numbered as they first appear."""
    faces = np.frombuffer(full[1], dtype="<u2").reshape(-1, 3)
    wanted = np.frombuffer(reduced[1], dtype="<u2")
    count = len(wanted) // 3
    if not 0 < count < len(faces):
        return False
    source = np.frombuffer(full[0], dtype=np.uint8).reshape(-1, _RECORD)
    target = np.frombuffer(reduced[0], dtype=np.uint8).reshape(-1, _RECORD)
    # The old writer stepped by ceil(triangles / wanted), which is also ceil(triangles / picked).
    # Collapsed triangles were dropped after the picking, so a step may pick a few more than are stored.
    steps = {-(-len(faces) // picks) for picks in range(count, min(len(faces), count + count // 10 + 2))}
    for step in sorted(steps - {1}, reverse=True):
        picked = faces[::step]
        a, b, c = picked.T
        picked = picked[(a != b) & (b != c) & (a != c)].ravel()
        if len(picked) != len(wanted):
            continue
        used, first, inverse = np.unique(picked, return_index=True, return_inverse=True)
        if len(used) != len(target):
            continue
        order = np.argsort(first)
        number = np.empty(len(used), dtype=np.int64)
        number[order] = np.arange(len(used))
        if not np.array_equal(number[inverse], wanted):
            continue
        kept = source[used[order]]
        # The numbering proves nothing for a part whose triangles share no vertices, and neither does
        # a UV that is the same everywhere.
        same = [len(np.unique(target[:, low:high], axis=0)) > 2
                and np.mean(np.all(kept[:, low:high] == target[:, low:high], axis=1)) >= 0.9 for low, high in _LANES]
        if (all if count < _FEW_TRIANGLES else any)(same):
            return True
    return False


def _broken(layout: _Layout) -> dict[int, tuple[int, ...]]:
    found = {}
    for part, levels in layout.records.items():
        if any(_is_thinned(levels[0], level) for level in levels[1:]):
            # One pass wrote all of a part's lower LODs, down to the one-triangle ones that prove nothing alone.
            found[part] = tuple(lod for lod in range(1, len(levels))
                                if levels[lod][1] and len(levels[lod][1]) < len(levels[0][1]))
    return found


def broken_pac_lods(data: bytes) -> dict[int, tuple[int, ...]]:
    """The lower LODs of each part that an old CDMW version left as loose triangles.

    Empty for an intact file, and for one whose LODs CDMW cannot read.
    """
    try:
        layout = _layout(bytes(data))
    except ValueError:
        return {}
    return _broken(layout) if layout is not None else {}


def pac_lod_counts(data: bytes) -> tuple[PacLodCount, ...]:
    """Vertex and triangle counts of every part at every LOD. Raises ValueError when they cannot be read."""
    layout = _layout(bytes(data))
    if layout is None:
        return ()
    broken = _broken(layout)
    return tuple(
        PacLodCount(part, str(layout.descriptors[part].name), lod, len(vertices) // _RECORD, len(indices) // 6,
                    lod in broken.get(part, ()))
        for part in sorted(layout.records) for lod, (vertices, indices) in enumerate(layout.records[part])
    )


def repair_pac_lods(
    data: bytes, broken: Mapping[int, tuple[int, ...]] | None = None,
) -> tuple[bytes, dict[int, tuple[int, ...]]]:
    """Give every broken lower LOD the part's full model. Returns the file and what was rebuilt.

    ``broken`` names the LODs when they were found in the file an edit started
    from: an edit that removed triangles from the full model hides the pattern
    in its output. LODs that already hold the full model are left alone.
    """
    data = bytes(data)
    layout = _layout(data)
    if layout is None:
        return data, {}
    wanted = dict(_broken(layout) if broken is None else broken)
    rebuilt = {}
    for part, lods in wanted.items():
        levels = layout.records.get(part)
        if levels is None:
            raise ValueError("The edited PAC no longer has the parts whose LODs need rebuilding.")
        changed = tuple(lod for lod in lods if lod < min(len(levels), layout.descriptors[part].stored_lod_count)
                        and levels[lod] != levels[0])
        if changed and levels[0][1]:
            rebuilt[part] = changed
    if not rebuilt:
        return data, {}

    head = layout.sections[0]
    metadata = bytearray(data[head["offset"]:head["offset"] + head["size"]])
    for part, lods in rebuilt.items():
        descriptor = layout.descriptors[part]
        counts = descriptor.descriptor_offset - head["offset"] + 40
        vertices, indices = layout.records[part][0]
        for lod in lods:
            layout.records[part][lod] = (vertices, indices)
            struct.pack_into("<H", metadata, counts + lod * 2, len(vertices) // _RECORD)
            struct.pack_into("<I", metadata, counts + descriptor.stored_lod_count * 2 + lod * 4, len(indices) // 2)
    payloads, splits, geometry = {}, {}, set()
    for lod in range(layout.lod_count):
        index = layout.lod0_section - lod
        section = layout.sections[index]
        geometry.add(index)
        levels = [layout.records[part][lod] for part in range(len(layout.descriptors))]
        vertices = b"".join(level[0] for level in levels)
        payload = vertices + b"".join(level[1] for level in levels)
        if not any(lod in lods for lods in rebuilt.values()):
            stored = data[section["offset"]:section["offset"] + section["size"]]
            if payload != stored:
                raise ValueError(f"PAC LOD {lod} holds data CDMW does not know, so its LODs cannot be rebuilt.")
        payloads[index], splits[index] = payload, len(vertices)
    preserved = {index: data[row["offset"]:row["offset"] + row["size"]]
                 for index, row in layout.sections.items() if index and index not in geometry}
    result = _assemble_pac_sections(data, metadata, payloads, splits, preserved, layout.lod0_section, layout.lod_count)

    _require_pac_rebuild_reads_back_lod0(result, "", layout.lod0_section)
    checked = _layout(result)
    if checked is None or checked.records != layout.records:
        raise ValueError("The rebuilt PAC LODs did not read back as written.")
    return result, rebuilt


def repair_edited_pac(original: bytes, edited: bytes) -> tuple[bytes, dict[int, tuple[int, ...]]]:
    """Rebuild the LODs that ``edited`` took over broken from ``original``.

    A part the edit already wrote with new LODs is left as written.
    """
    broken = broken_pac_lods(original)
    if not broken:
        return edited, {}
    source, target = _layout(bytes(original)), _layout(bytes(edited))
    if target is None:
        return edited, {}
    wanted = _broken(target)
    for part, descriptor in enumerate(target.descriptors):
        # The edit may have left out or moved parts, so a part is known by its name and stored triangles.
        for origin, lods in broken.items():
            if (part not in wanted and source.descriptors[origin].name == descriptor.name
                    and all(source.records[origin][lod][1] == target.records[part][lod][1]
                            for lod in lods if lod < target.lod_count)):
                wanted[part] = lods
    return repair_pac_lods(edited, wanted)


__all__ = ["PacLodCount", "broken_pac_lods", "pac_lod_counts", "repair_edited_pac", "repair_pac_lods"]
