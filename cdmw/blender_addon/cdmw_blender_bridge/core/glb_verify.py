"""Verify a GLB before it is published (`B6`) and again before CDMW reads it.

Catches truncation, chunk tampering, out-of-range accessors, non-finite
geometry, lost CDMW vertex ids and influence overruns, whichever add-on or
glTF hook produced them.

Pure Python 3.11: no `bpy`, no `cdmw`.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from pathlib import Path
from typing import Any, Mapping, Sequence

from .checks import WEIGHT_EPSILON, vertex_limit

GLB_MAGIC = 0x46546C67
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942
VERTEX_ID_ATTRIBUTE = "_CDMW_VERTEX_ID"
MAX_GLB_BYTES = 1024 * 1024 * 1024

_COMPONENTS = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
_NORMALIZED_MAX = {5121: 255.0, 5123: 65535.0, 5120: 127.0, 5122: 32767.0}


class GlbError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def parse_glb(data: bytes) -> tuple[dict[str, Any], bytes]:
    if len(data) < 20:
        raise GlbError("GLB_TRUNCATED", "The GLB is shorter than its header.")
    if len(data) > MAX_GLB_BYTES:
        raise GlbError("GLB_TOO_LARGE", "The GLB exceeds 1 GiB.")
    magic, version, length = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC:
        raise GlbError("GLB_MAGIC", "The file is not a GLB.")
    if version != 2:
        raise GlbError("GLB_VERSION", f"GLB version {version} is not 2.")
    if length != len(data):
        raise GlbError("GLB_LENGTH", f"The GLB header says {length} bytes; the file has {len(data)}.")
    offset = 12
    document = None
    binary = b""
    index = 0
    while offset < length:
        if offset + 8 > length:
            raise GlbError("GLB_TRUNCATED", "A GLB chunk header is cut short.")
        chunk_length, chunk_type = struct.unpack_from("<II", data, offset)
        start, end = offset + 8, offset + 8 + chunk_length
        if end > length or chunk_length % 4:
            raise GlbError("GLB_CHUNK", "A GLB chunk overruns the file or is not 4-byte aligned.")
        if index == 0:
            if chunk_type != CHUNK_JSON:
                raise GlbError("GLB_CHUNK", "The first GLB chunk is not JSON.")
            try:
                document = json.loads(data[start:end].decode("utf-8").rstrip(" \x00"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise GlbError("GLB_JSON", f"The GLB JSON chunk is invalid: {exc}") from None
        elif index == 1 and chunk_type == CHUNK_BIN:
            binary = data[start:end]
        offset = end
        index += 1
    if not isinstance(document, dict):
        raise GlbError("GLB_JSON", "The GLB has no JSON document.")
    return document, binary


def pack_glb_chunks(document: Mapping[str, Any], binary: bytes = b"") -> bytes:
    """Serialize a `(document, binary)` glTF pair back into a 4-byte-aligned GLB v2."""

    raw = json.dumps(document, separators=(",", ":")).encode("utf-8")
    raw += b" " * (-len(raw) % 4)
    padded_binary = binary + (b"\x00" * (-len(binary) % 4)) if binary else b""
    total = 12 + 8 + len(raw) + (8 + len(padded_binary) if padded_binary else 0)
    out = bytearray(struct.pack("<III", GLB_MAGIC, 2, total))
    out += struct.pack("<II", len(raw), CHUNK_JSON) + raw
    if padded_binary:
        out += struct.pack("<II", len(padded_binary), CHUNK_BIN) + padded_binary
    return bytes(out)


def _accessor_rows(document: Mapping[str, Any], binary: bytes, index: int) -> list[tuple[float, ...]]:
    accessors = document.get("accessors") or []
    if not 0 <= index < len(accessors):
        raise GlbError("GLB_ACCESSOR", f"Accessor {index} does not exist.")
    accessor = accessors[index]
    component = _COMPONENTS.get(accessor.get("componentType"))
    width = _WIDTH.get(accessor.get("type"))
    count = accessor.get("count")
    if component is None or width is None or type(count) is not int or count < 0:
        raise GlbError("GLB_ACCESSOR", f"Accessor {index} has an invalid type.")
    if "sparse" in accessor:
        raise GlbError("GLB_ACCESSOR", f"Accessor {index} is sparse; the bridge exports dense accessors.")
    view_index = accessor.get("bufferView")
    if view_index is None:
        return [tuple([0.0] * width)] * count
    views = document.get("bufferViews") or []
    if not 0 <= view_index < len(views):
        raise GlbError("GLB_ACCESSOR", f"Accessor {index} names a missing buffer view.")
    view = views[view_index]
    buffers = document.get("buffers") or []
    if view.get("buffer") != 0 or not buffers or "uri" in buffers[0]:
        raise GlbError("GLB_BUFFER", "A GLB accessor reads an external buffer.")
    declared = int(buffers[0].get("byteLength", -1))
    if declared < 0 or declared > len(binary):
        raise GlbError("GLB_BUFFER", "The GLB buffer is longer than its BIN chunk.")
    code, size = component
    element = size * width
    stride = int(view.get("byteStride") or element)
    view_start = int(view.get("byteOffset", 0))
    view_length = int(view.get("byteLength", -1))
    start = view_start + int(accessor.get("byteOffset", 0))
    needed = (count - 1) * stride + element if count else 0
    if view_length < 0 or view_start + view_length > declared or start + needed > view_start + view_length:
        raise GlbError("GLB_ACCESSOR", f"Accessor {index} reads past its buffer view.")
    parser = struct.Struct("<" + code * width)
    normalized = bool(accessor.get("normalized")) and accessor.get("componentType") in _NORMALIZED_MAX
    scale = _NORMALIZED_MAX.get(accessor.get("componentType"), 1.0)
    if stride == element:
        slice_view = memoryview(binary)[start : start + count * element]
        if not normalized:
            return list(parser.iter_unpack(slice_view))
        return [tuple(v / scale for v in values) for values in parser.iter_unpack(slice_view)]
    unpack = parser.unpack_from
    rows = []
    for row in range(count):
        values = unpack(binary, start + row * stride)
        rows.append(tuple(v / scale for v in values) if normalized else values)
    return rows


def verify_glb(data: bytes, *, expected_parts: Sequence[Mapping[str, Any]] = (),
               require_vertex_ids: bool = False, max_influences: Mapping[str, int | str] | None = None) -> dict[str, Any]:
    """Verify `data`; return a summary, or raise `GlbError` naming the first fault.

    `expected_parts` rows name `mesh` (glTF mesh name) and optionally
    `vertices`. `max_influences` maps a mesh name to a constant limit or
    the package's mixed-capacity string, indexed by _CDMW_VERTEX_ID.
    """

    document, binary = parse_glb(data)
    if (document.get("asset") or {}).get("version") != "2.0":
        raise GlbError("GLB_ASSET", "The GLB does not declare glTF 2.0.")
    if document.get("extensionsRequired"):
        raise GlbError("GLB_EXTENSION", "The GLB requires extensions: " + ", ".join(document["extensionsRequired"]))
    meshes = []
    for mesh_index, mesh in enumerate(document.get("meshes") or []):
        name = str(mesh.get("name") or f"mesh_{mesh_index}")
        primitives = []
        for primitive in mesh.get("primitives") or []:
            attributes = primitive.get("attributes") or {}
            if "POSITION" not in attributes:
                raise GlbError("GLB_POSITION", f"Mesh {name!r} has a primitive without positions.")
            positions = _accessor_rows(document, binary, attributes["POSITION"])
            if not all(math.isfinite(v) for row in positions for v in row):
                raise GlbError("NON_FINITE", f"Mesh {name!r} has a non-finite position.")
            count = len(positions)
            for attribute, accessor in attributes.items():
                rows = _accessor_rows(document, binary, accessor)
                if len(rows) != count:
                    raise GlbError("GLB_ATTRIBUTE", f"Mesh {name!r} attribute {attribute} has {len(rows)} rows, not {count}.")
                if attribute.startswith(("NORMAL", "TEXCOORD", "WEIGHTS")) or attribute == VERTEX_ID_ATTRIBUTE:
                    if not all(math.isfinite(v) for row in rows for v in row):
                        raise GlbError("NON_FINITE", f"Mesh {name!r} has a non-finite {attribute}.")
            has_ids = VERTEX_ID_ATTRIBUTE in attributes
            influences = 0
            limits = (max_influences or {}).get(name)
            if (require_vertex_ids or isinstance(limits, str)) and not has_ids:
                raise GlbError("ID_MISSING", f"Mesh {name!r} lost its {VERTEX_ID_ATTRIBUTE} attribute.")
            weight_sets = sorted(key for key in attributes if key.startswith("WEIGHTS_"))
            if weight_sets:
                columns = [_accessor_rows(document, binary, attributes[key]) for key in weight_sets]
                ids = (_accessor_rows(document, binary, attributes[VERTEX_ID_ATTRIBUTE])
                       if isinstance(limits, str) else None)
                for row in range(count):
                    used = sum(1 for column in columns for v in column[row] if v > WEIGHT_EPSILON)
                    influences = max(influences, used)
                    if limits is not None:
                        limit = vertex_limit(limits, ids[row][0] if ids is not None else None)
                        if used > limit:
                            raise GlbError("INFLUENCE_LIMIT", f"Mesh {name!r} row {row} uses {used} bone influences; "
                                                              f"the limit is {limit}.")
            index_count = 0
            if "indices" in primitive:
                indices = _accessor_rows(document, binary, primitive["indices"])
                index_count = len(indices)
                if any(not 0 <= int(row[0]) < count for row in indices):
                    raise GlbError("GLB_INDEX", f"Mesh {name!r} has an index past its vertices.")
            primitives.append({"vertices": count, "indices": index_count, "has_vertex_ids": has_ids,
                               "max_influences": influences, "attributes": sorted(attributes)})
        meshes.append({"name": name, "primitives": primitives,
                       "vertices": sum(p["vertices"] for p in primitives)})
    by_name = {mesh["name"]: mesh for mesh in meshes}
    if len(by_name) != len(meshes):
        raise GlbError("PART_DUPLICATED", "Two GLB meshes share a name, so Parts cannot be told apart.")
    for name in (max_influences or {}):
        # A limit for a mesh that is not there fails closed: a renamed datablock must not skip it.
        if name not in by_name:
            raise GlbError("PART_MISSING", f"The GLB has no mesh {name!r} to hold to its influence limit.")
    for expected in expected_parts:
        name = str(expected.get("mesh", ""))
        mesh = by_name.get(name)
        if mesh is None:
            raise GlbError("PART_MISSING", f"The GLB has no mesh {name!r}.")
        if "vertices" in expected and mesh["vertices"] < int(expected["vertices"]):
            raise GlbError("GLB_VERTEX_COUNT", f"Mesh {name!r} has {mesh['vertices']} vertices; "
                                               f"{expected['vertices']} were sent.")
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "meshes": meshes,
            "nodes": len(document.get("nodes") or []), "skins": len(document.get("skins") or []),
            "generator": str((document.get("asset") or {}).get("generator", ""))}


def verify_glb_file(path: Path | str, **options: Any) -> dict[str, Any]:
    path = Path(path)
    if path.stat().st_size > MAX_GLB_BYTES:
        raise GlbError("GLB_TOO_LARGE", f"{path.name} exceeds 1 GiB.")
    return verify_glb(path.read_bytes(), **options)


def part_tables_from_parsed(document: Mapping[str, Any], binary: bytes) -> dict[str, dict[str, Any]]:
    """Compute part tables from an already-parsed `(document, binary)` GLB pair."""

    from .checks import topology_record

    tables: dict[str, dict[str, Any]] = {}
    for mesh_index, mesh in enumerate(document.get("meshes") or []):
        name = str(mesh.get("name") or f"mesh_{mesh_index}")
        faces: list[tuple[int, ...]] = []
        normals: dict[int, tuple[float, ...]] = {}
        ids_seen: set[int] = set()
        has_ids = True
        for primitive in mesh.get("primitives") or []:
            attributes = primitive.get("attributes") or {}
            positions = _accessor_rows(document, binary, attributes["POSITION"])
            if VERTEX_ID_ATTRIBUTE in attributes:
                ids = [int(round(row[0])) for row in _accessor_rows(document, binary, attributes[VERTEX_ID_ATTRIBUTE])]
            else:
                has_ids = False
                ids = list(range(len(positions)))
            if "NORMAL" in attributes:
                for vid, normal in zip(ids, _accessor_rows(document, binary, attributes["NORMAL"])):
                    normals.setdefault(vid, tuple(float(v) for v in normal))
            ids_seen.update(ids)
            if int(primitive.get("mode", 4)) != 4:
                raise GlbError("GLB_MODE", f"Mesh {name!r} is not made of triangles.")
            if "indices" in primitive:
                flat = [int(row[0]) for row in _accessor_rows(document, binary, primitive["indices"])]
            else:
                flat = list(range(len(positions)))
            faces.extend(tuple(ids[i] for i in flat[k:k + 3]) for k in range(0, len(flat) - 2, 3))
        tables[name] = {
            "vertex_count": len(ids_seen),
            "has_vertex_ids": has_ids,
            **topology_record(faces),
            "faces": faces,
            "source_normals": [list(normals.get(i, (0.0, 0.0, 0.0))) for i in range(max(ids_seen, default=-1) + 1)],
        }
    return tables


def pac_bind_positions(data: bytes) -> dict[int, list[tuple[float, ...]]]:
    """Original rest positions in _CDMW_VERTEX_ID order for marked CDMW PACs."""
    document, binary = parse_glb(data)
    positions = {}
    for mesh in document.get("meshes", ()):
        extras = mesh.get("extras") or {}
        if not extras.get("cdmw_pac_bind_positions"):
            continue
        primitive, = mesh["primitives"]
        attributes = primitive["attributes"]
        rows = _accessor_rows(document, binary, attributes["POSITION"])
        ids = _accessor_rows(document, binary, attributes[VERTEX_ID_ATTRIBUTE])
        if len(ids) != len(rows) or any(row != (i,) for i, row in enumerate(ids)):
            raise GlbError("ID_INVALID", f"Mesh {mesh.get('name')!r} has no ordered PAC vertex table.")
        positions[int(extras["cdmw_part_index"])] = rows
    return positions


def part_tables(data: bytes) -> dict[str, dict[str, Any]]:
    """Per glTF mesh: the CDMW vertex ids, faces in id space, source normals and topology signature.

    CDMW writes these into `package.json` from its own GLB; the add-on
    computes the same from what it sends, so both sides judge one baseline.
    """

    document, binary = parse_glb(data)
    return part_tables_from_parsed(document, binary)


__all__ = [
    "GlbError",
    "VERTEX_ID_ATTRIBUTE",
    "pac_bind_positions",
    "pack_glb_chunks",
    "parse_glb",
    "part_tables",
    "part_tables_from_parsed",
    "verify_glb",
    "verify_glb_file",
]
