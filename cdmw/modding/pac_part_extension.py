"""Give a PAC more parts than the game's file has.

A new part starts as an exact copy of one the file already has: its descriptor, its
vertex and index records at every LOD, and its material wrapper in the ``.pac_xml``.
Every writer can then treat it like any other part.

The part count is a plain u16 in the metadata, followed by one record per part (name,
material name, descriptor). What follows is read in sequence, and only the LOD table
in front holds file offsets. Each LOD stores the vertices of every part in record
order and then the indices, so a new part goes last in each. Checked against all
13,048 shipped files of build 1.0.0.4090: up to 69 parts, and 44 on player armor. The
game's loader uses the count as its loop limit and compares it with no maximum.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import re
import struct

from cdmw.core.pac_xml_standard_material import wrapper_key
from cdmw.modding.mesh_parser import _find_pac_descriptors, _pac_names_filling_gap, _parse_par_sections
from cdmw.modding.pabv_parser import decode_pac_embedded_volumes
from cdmw.modding.pac_cloth_guide_builder import _validate_metadata_tail

#: No shipped model goes far beyond this, so nothing larger has been seen to work.
PART_LIMIT = 64
PAC_NOT_READABLE = "New parts are not available because CDMW cannot read this .pac file completely."
_STRIDE = 40


@dataclass(frozen=True, slots=True)
class AddedPart:
    """One new part: its name, and the index of the part it was copied from."""

    name: str
    source_index: int


@dataclass(frozen=True, slots=True)
class PacPartExtension:
    """The parts added to one exact game file, and the file they make of it."""

    target_sha256: str
    result_sha256: str
    parts: tuple[AddedPart, ...]

    def to_dict(self):
        return {"target_sha256": self.target_sha256, "result_sha256": self.result_sha256,
                "parts": [[part.name, part.source_index] for part in self.parts]}

    @classmethod
    def from_dict(cls, value):
        try:
            digests = value["target_sha256"], value["result_sha256"]
            parts = tuple(AddedPart(name, index) for name, index in value["parts"])
            valid = (set(value) == {"target_sha256", "result_sha256", "parts"} and 0 < len(parts) < PART_LIMIT
                     and all(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) for digest in digests)
                     and all(_valid_name(part.name) and type(part.source_index) is int and part.source_index >= 0
                             for part in parts))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError("Invalid new part settings.")
        return cls(*digests, parts)


@dataclass(frozen=True, slots=True)
class _Lod:
    start: int
    #: Where each part's vertices and indices start, with the end of the last as one more.
    vertices: tuple[int, ...]
    indices: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class PacPartLayout:
    metadata: int
    lod_count: int
    count_at: int
    names: tuple[str, ...]
    #: (start of its names, start of its descriptor, end) per part.
    records: tuple[tuple[int, int, int], ...]
    #: Highest detail first, as the metadata lists them.
    lods: tuple[_Lod, ...]


def _valid_name(name):
    return isinstance(name, str) and 0 < len(name) < 200 and re.fullmatch(r"[A-Za-z0-9_]+", name) is not None


def pac_part_layout(data):
    """Where the file keeps each part. Refused unless every byte is accounted for."""
    if len(data) < 80 or data[:6] != b"PAR \x03\x09":
        raise ValueError(PAC_NOT_READABLE)
    sections = _parse_par_sections(data)
    metadata, lods = sections[0]["offset"], data[sections[0]["offset"] + 4]
    end = metadata + sections[0]["size"]
    if (not 2 <= lods <= 4 or [section["index"] for section in sections] != list(range(lods + 1))
            or any(a["offset"] + a["size"] != b["offset"] for a, b in zip(sections, sections[1:]))
            or sections[-1]["offset"] + sections[-1]["size"] != len(data)):
        raise ValueError(PAC_NOT_READABLE)
    if any(struct.unpack_from("<I", data, 16 + 8 * section["index"])[0] not in (0, section["size"])
           for section in sections):
        raise ValueError(PAC_NOT_READABLE)
    count_at = metadata + 5 + 8 * lods
    count, = struct.unpack_from("<H", data, count_at)
    descriptors = _find_pac_descriptors(data, metadata, sections[0]["size"], lods)
    if not count or len(descriptors) != count:
        raise ValueError(PAC_NOT_READABLE)
    records, position = [], count_at + 2
    for descriptor in descriptors:
        start = descriptor.descriptor_offset
        if _pac_names_filling_gap(data[metadata:end], position - metadata, start - metadata) is None:
            raise ValueError(PAC_NOT_READABLE)
        # A part that skips the last LODs has a shorter descriptor.
        records.append((position, start, start + 40 + 6 * descriptor.stored_lod_count))
        position = records[-1][2]
    try:
        model = decode_pac_embedded_volumes(data)
        _validate_metadata_tail(data, model.file_end, end, model.metadata_flags)
    except ValueError as exc:
        # Which record it is that CDMW cannot decode says nothing to a modder.
        raise ValueError(PAC_NOT_READABLE) from exc
    levels = []
    for lod in range(lods):
        section = sections[lods - lod]
        vertices, indices = [section["offset"]], []
        for descriptor in descriptors:
            vertices.append(vertices[-1] + _STRIDE * descriptor.vertex_counts[lod])
        indices.append(vertices[-1])
        for descriptor in descriptors:
            indices.append(indices[-1] + 2 * descriptor.index_counts[lod])
        stored = struct.unpack_from("<I", data, metadata + 5 + 4 * lod)[0], \
            struct.unpack_from("<I", data, metadata + 5 + 4 * lods + 4 * lod)[0]
        if stored != (vertices[0], indices[0]) or indices[-1] != section["offset"] + section["size"]:
            raise ValueError(PAC_NOT_READABLE)
        levels.append(_Lod(section["offset"], tuple(vertices), tuple(indices)))
    return PacPartLayout(metadata, lods, count_at, tuple(d.name for d in descriptors), tuple(records), tuple(levels))


def _write(data, layout, records, vertices, indices):
    """The file with these part records and, per LOD, these vertex and index bytes."""
    metadata = bytearray(data[layout.metadata:layout.count_at] + struct.pack("<H", len(records))
                         + b"".join(records) + data[layout.records[-1][2]:layout.lods[-1].start])
    header, body = bytearray(data[:layout.metadata]), b""
    struct.pack_into("<2I", header, 16, 0, len(metadata))
    position = len(header) + len(metadata)
    for lod in reversed(range(layout.lod_count)):
        block = vertices[lod] + indices[lod]
        struct.pack_into("<I", metadata, 5 + 4 * lod, position)
        struct.pack_into("<I", metadata, 5 + 4 * layout.lod_count + 4 * lod, position + len(vertices[lod]))
        struct.pack_into("<2I", header, 16 + 8 * (layout.lod_count - lod), 0, len(block))
        position += len(block)
        body += block
    return bytes(header + metadata) + body


def add_pac_parts(data, parts):
    """``data`` with a copy of each named source part behind its own, and the contract."""
    parts = tuple(parts)
    layout = pac_part_layout(data)
    count = len(layout.records)
    taken = {wrapper_key(name) for name in layout.names}
    for part in parts:
        if not _valid_name(part.name) or not 0 <= part.source_index < count:
            raise ValueError("Invalid new part settings.")
        if wrapper_key(part.name) in taken:
            raise ValueError(f"This model already has a part named {part.name}.")
        taken.add(wrapper_key(part.name))
    if not parts or count + len(parts) > PART_LIMIT:
        raise ValueError(f"A model can hold up to {PART_LIMIT} parts. This one has {count}.")

    def record(part):
        start, descriptor, end = layout.records[part.source_index]
        material = data[start + 1 + data[start]:descriptor]
        return bytes([len(part.name)]) + part.name.encode("ascii") + material + data[descriptor:end]

    def grown(rows):
        return data[rows[0]:rows[-1]] + b"".join(data[rows[p.source_index]:rows[p.source_index + 1]] for p in parts)

    result = _write(data, layout, [data[start:end] for start, _descriptor, end in layout.records] + [record(p) for p in parts],
                    [grown(lod.vertices) for lod in layout.lods], [grown(lod.indices) for lod in layout.lods])
    contract = PacPartExtension(hashlib.sha256(data).hexdigest(), hashlib.sha256(result).hexdigest(), parts)
    if remove_pac_parts(result, contract) != data:
        raise ValueError("The new parts did not pass their own check.")
    return result, contract


def remove_pac_parts(data, contract):
    """The game's own file again. The exact inverse of ``add_pac_parts``."""
    if hashlib.sha256(data).hexdigest() != contract.result_sha256:
        raise ValueError("The model's new parts no longer match its game file.")
    layout = pac_part_layout(data)
    kept = len(layout.records) - len(contract.parts)
    if kept < 1:
        raise ValueError("The model's new parts no longer match its game file.")
    result = _write(data, layout, [data[start:end] for start, _descriptor, end in layout.records[:kept]],
                    [data[lod.vertices[0]:lod.vertices[kept]] for lod in layout.lods],
                    [data[lod.indices[0]:lod.indices[kept]] for lod in layout.lods])
    if hashlib.sha256(result).hexdigest() != contract.target_sha256:
        raise ValueError("The model's new parts no longer match its game file.")
    return result


def extended_pac(data, contract):
    """``data``, the game's own file, with the parts of a saved contract."""
    result, made = add_pac_parts(data, contract.parts)
    if made != contract:
        raise ValueError("The model's new parts no longer match its game file.")
    return result


def moved_part(part, before, after, index, copied_to=None):
    """A copy of a parsed LOD0 part whose file offsets follow it from one layout to the other.

    ``copied_to`` names the new part that starts as a copy of part ``index``.
    """
    new = index if copied_to is None else copied_to
    vertices = after.lods[0].vertices[new] - before.lods[0].vertices[index]
    indices = after.lods[0].indices[new] - before.lods[0].indices[index]
    return replace(
        part, source_vertex_offsets=[offset + vertices for offset in part.source_vertex_offsets],
        source_index_offset=part.source_index_offset + indices if part.source_index_offset >= 0 else -1,
        # New records are written behind the others, so those keep their place.
        source_descriptor_offset=part.source_descriptor_offset if copied_to is None else after.records[new][1])


_VECTOR = re.compile(r'<Vector Name="_subMeshResources"(?P<attrs>[^>]*)>(?P<body>.*?</SkinnedMeshMaterialWrapper>)(?=\s*</Vector>)', re.S)
_WRAPPER = re.compile(r'(?P<gap>\s*)<SkinnedMeshMaterialWrapper\b(?P<attrs>[^>]*)>.*?</SkinnedMeshMaterialWrapper>', re.S)
_NAME = re.compile(r'(?<=\b_subMeshName=")[^"]*')
_ITEM = re.compile(r'(?<=\bItemID=")\d+')
_BASE = re.compile(r'(?<=\bIdBase=")\d+')


def add_pac_xml_parts(text, copies, donor=None):
    """``text`` with a wrapper for each ``(source wrapper, new part name)`` in every colour variant.

    A new wrapper is a copy of its source's in ``donor``, the same document as the game
    has it, and goes behind the others because the file lists its parts in their order.
    """
    vectors = list(_VECTOR.finditer(text))
    donors = list(_VECTOR.finditer(donor if donor is not None else text))
    if not vectors or len(vectors) != len(donors):
        raise ValueError("New parts need a readable material file (.pac_xml) for this model.")
    copies = [(wrapper_key(source), name.casefold()) for source, name in copies]
    pieces, position, added = [], 0, set()
    for vector, original in zip(vectors, donors):
        rows = {wrapper_key(_NAME.search(row["attrs"])[0]): row for row in _WRAPPER.finditer(original["body"])
                if _NAME.search(row["attrs"])}
        used = [int(value[0]) for row in _WRAPPER.finditer(vector["body"]) if (value := _ITEM.search(row["attrs"]))]
        base = _BASE.search(vector["attrs"])
        number = max([*used, int(base[0]) if base else 0])
        extra = []
        for source, name in copies:
            row = rows.get(source)
            if row is None:
                continue
            number += 1
            tag, rest = row[0].split(">", 1)
            tag = _ITEM.sub(str(number), _NAME.sub(name, tag, count=1), count=1)
            extra.append(f"{tag}>{rest}")
            added.add(name)
        attributes = _BASE.sub(str(number), vector["attrs"], count=1) if extra else vector["attrs"]
        pieces += [text[position:vector.start("attrs")], attributes, text[vector.end("attrs"):vector.end("body")], *extra]
        position = vector.end("body")
    missing = [name for _source, name in copies if name not in added]
    if missing:
        raise ValueError("New parts need a readable material file (.pac_xml) for this model.")
    return "".join((*pieces, text[position:]))


__all__ = ["PART_LIMIT", "AddedPart", "PacPartExtension", "add_pac_parts", "add_pac_xml_parts", "extended_pac",
           "moved_part", "pac_part_layout", "remove_pac_parts"]
