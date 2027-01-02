"""Send-time validation rules shared by the Blender panel and CDMW.

The add-on gathers a plain snapshot of each tagged Part from Blender; these
rules judge it. CDMW runs the same rules on the snapshot it receives, so a
return Blender passed cannot be judged differently in CDMW.

Pure Python 3.11: no `bpy`, no `cdmw`.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Mapping, Sequence

#: Corners sharing a CDMW vertex id may differ by this much and still fold
#: back into one game vertex (`cdmw/modding/mesh_interchange_identity.py`).
SPLIT_MERGE_MAX_DEGREES = 30.0
#: Bone influences a Part keeps when its PAC retains a cloth binding.
CLOTH_RETAINED_MAX_INFLUENCES = 4
#: Bone influences an ordinary skinned PAC Part holds.
ORDINARY_MAX_INFLUENCES = 6
WEIGHT_EPSILON = 1e-6
UV_EPSILON = 1e-5
ID_EPSILON = 1e-3

BLOCK, WARN, INFO = "block", "warn", "info"

#: Modifiers that add or remove geometry; a GLB written with them unapplied
#: is not what the artist sees, and applied they change topology.
TOPOLOGY_MODIFIERS = frozenset({
    "SUBSURF", "MULTIRES", "DECIMATE", "MIRROR", "SOLIDIFY", "REMESH", "WELD", "BEVEL", "ARRAY", "BOOLEAN",
    "NODES", "SCREW", "SKIN", "TRIANGULATE", "WIREFRAME", "BUILD", "MASK", "EDGE_SPLIT", "EXPLODE",
})
#: Modifiers that only move vertices; `export_apply=False` does not send them.
DEFORM_MODIFIERS = frozenset({
    "CAST", "CORRECTIVE_SMOOTH", "CURVE", "DISPLACE", "HOOK", "LAPLACIANDEFORM", "LAPLACIANSMOOTH", "LATTICE",
    "MESH_DEFORM", "SHRINKWRAP", "SIMPLE_DEFORM", "SMOOTH", "SURFACE_DEFORM", "WARP", "WAVE", "VOLUME_DISPLACE",
})

#: code -> (severity, routes it blocks, Auto-Fixer id or None, suggested route or None)
RULES: dict[str, tuple[str, frozenset[str], str | None, str | None]] = {
    "ID_MISSING": (BLOCK, frozenset({"edit"}), None, "replacement"),
    "ID_INVALID": (BLOCK, frozenset({"edit"}), None, "replacement"),
    "PART_MISSING": (BLOCK, frozenset({"edit"}), None, "replacement"),
    "EMPTY_PART": (BLOCK, frozenset({"edit", "replacement", "new_item"}), None, None),
    "EXTRA_MATERIAL": (BLOCK, frozenset({"edit"}), None, "replacement"),
    "PART_DUPLICATED": (BLOCK, frozenset({"edit", "replacement", "new_item"}), "detach_duplicate_tags", "replacement"),
    "TOPOLOGY_CHANGED": (BLOCK, frozenset({"edit"}), None, "replacement"),
    "MODIFIER_TOPOLOGY": (BLOCK, frozenset({"edit", "replacement", "new_item"}), "apply_topology_modifiers", None),
    "HARD_EDGE": (BLOCK, frozenset({"edit"}), "smooth_seam_normals", None),
    "UV_SEAM_ADDED": (BLOCK, frozenset({"edit"}), None, "replacement"),
    "INFLUENCE_LIMIT": (BLOCK, frozenset({"edit", "replacement", "new_item"}), "limit_weights", None),
    "ZERO_WEIGHT": (BLOCK, frozenset({"edit", "replacement", "new_item"}), "assign_nearest_weight", None),
    "UNKNOWN_BONE": (BLOCK, frozenset({"edit"}), "remap_unknown_bones", "replacement"),
    "NON_FINITE": (BLOCK, frozenset({"edit", "replacement", "new_item"}), "sanitize_non_finite", None),
    "LOOSE_VERTICES": (WARN, frozenset({"edit"}), "delete_loose_vertices", None),
    "MODIFIER_NOT_SENT": (BLOCK, frozenset({"edit", "replacement", "new_item"}), "apply_deforming_modifiers", None),
    "TRANSFORM_CHANGED": (WARN, frozenset(), "apply_transforms", None),
    "SHAPE_KEY_ACTIVE": (BLOCK, frozenset({"edit", "replacement", "new_item"}), "bake_shape_keys", None),
    "NORMALS_EDITED": (INFO, frozenset(), None, None),
    "EXTRA_OBJECT": (INFO, frozenset(), None, None),
    "NOT_RETURNED": (INFO, frozenset(), None, None),
}


#: Auto-Fixer id -> the fixer that gives the edit up instead of keeping it.
DISCARDING_FIXERS: dict[str, str] = {
    "apply_topology_modifiers": "remove_topology_modifiers",
    "apply_deforming_modifiers": "remove_deforming_modifiers",
    "bake_shape_keys": "reset_shape_keys",
}


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    part: str
    message: str
    count: int = 0
    fixer: str | None = None
    suggest_route: str | None = None
    blocks: tuple[str, ...] = ()
    elements: tuple[int, ...] = field(default=())

    def as_dict(self) -> dict[str, Any]:
        row = asdict(self)
        row["blocks"] = list(self.blocks)
        row["elements"] = list(self.elements[:64])
        return row


def finding(code: str, part: str, message: str, *, count: int = 0, elements: Iterable[int] = ()) -> Finding:
    severity, blocks, fixer, route = RULES[code]
    return Finding(code, severity, part, message, int(count), fixer, route, tuple(sorted(blocks)),
                   tuple(int(e) for e in list(elements)[:64]))


# -- shared topology identity -----------------------------------------------

def canonical_face(ids: Sequence[int]) -> tuple[int, ...]:
    """Rotate a face's id loop to start at its smallest id, keeping winding."""

    ids = tuple(int(i) for i in ids)
    if not ids:
        return ids
    start = ids.index(min(ids))
    return ids[start:] + ids[:start]


def triangulate(face: Sequence[int]) -> list[tuple[int, int, int]]:
    face = list(face)
    return [(face[0], face[i], face[i + 1]) for i in range(1, len(face) - 1)]


def topology_signature(faces_in_id_space: Iterable[Sequence[int]]) -> str:
    """SHA-256 over sorted canonical triangles in CDMW vertex-id space.

    Blender may keep a quad CDMW wrote as two triangles or the reverse;
    comparing triangles in id space ignores how faces are grouped but not
    which vertices they join or their winding.
    """

    triangles = sorted(canonical_face(tri) for face in faces_in_id_space for tri in triangulate(face))
    digest = hashlib.sha256()
    for tri in triangles:
        digest.update((",".join(map(str, tri)) + ";").encode("ascii"))
    return digest.hexdigest()


def repeated_triangles(faces_in_id_space: Iterable[Sequence[int]]) -> list[list[int]]:
    """The vertex sets joined by more than one triangle, whichever way those face.

    A Blender mesh keeps one face per vertex set, so an untouched model that
    repeats triangles comes back without the copies. A triangle that names a vertex
    twice is only a line, which Blender drops as well.
    """

    seen: set[tuple[int, ...]] = set()
    repeated: set[tuple[int, ...]] = set()
    for face in faces_in_id_space:
        for tri in triangulate(face):
            key = tuple(sorted(int(i) for i in tri))
            (repeated if key in seen or len(set(key)) < 3 else seen).add(key)
    return [list(key) for key in sorted(repeated)]


def _without_repeated(faces: Iterable[Sequence[int]], repeated: set[tuple[int, ...]]) -> tuple[str, set]:
    kept, found = [], set()
    for face in faces:
        for tri in triangulate(face):
            key = tuple(sorted(int(i) for i in tri))
            if key in repeated:
                found.add(key)
            else:
                kept.append(tri)
    return topology_signature(kept), found


def topology_record(faces_in_id_space: Sequence[Sequence[int]]) -> dict[str, Any]:
    """What a package says about a Part's faces, for `same_topology` to judge a return by."""

    record: dict[str, Any] = {"topology": topology_signature(faces_in_id_space)}
    repeated = repeated_triangles(faces_in_id_space)
    if repeated:
        record["repeated_triangles"] = repeated
        record["topology_once"] = _without_repeated(faces_in_id_space, set(map(tuple, repeated)))[0]
    return record


def same_topology(expected: Mapping[str, Any], faces_in_id_space: Sequence[Sequence[int]]) -> bool:
    """Whether a Part still has the faces it was sent with, allowing for the copies Blender drops."""

    if topology_signature(faces_in_id_space) == expected.get("topology"):
        return True
    repeated = {tuple(int(i) for i in row) for row in expected.get("repeated_triangles") or ()}
    if not repeated:
        return False
    signature, found = _without_repeated(faces_in_id_space, repeated)
    return found >= {key for key in repeated if len(set(key)) == 3} and signature == expected.get("topology_once")


def max_influences_for(part: Mapping[str, Any]) -> int:
    """Conservative Part limit when no individual source vertex is known."""

    value = part.get("max_influences")
    if type(value) is int and 1 <= value <= 8:
        return value
    return CLOTH_RETAINED_MAX_INFLUENCES if part.get("has_cloth_binding") else ORDINARY_MAX_INFLUENCES


def influence_limits_for(part: Mapping[str, Any]) -> int | str:
    """A single cap, or one digit per original PAC vertex for mixed cloth."""
    fallback = max_influences_for(part)
    limits = part.get("vertex_influence_limits")
    if (fallback == CLOTH_RETAINED_MAX_INFLUENCES and isinstance(limits, str)
            and len(limits) == part.get("vertex_count") and set(limits) == {"4", "6"}):
        return limits
    return fallback


def vertex_limit(limits: int | str, vertex_id: int | float | None) -> int:
    """Look up a source vertex, never a Blender index or glTF corner index."""
    if isinstance(limits, int):
        return limits
    if vertex_id is not None and math.isfinite(vertex_id):
        index = round(vertex_id)
        if abs(vertex_id - index) <= ID_EPSILON and 0 <= index < len(limits) and limits[index] == "6":
            return ORDINARY_MAX_INFLUENCES
    return CLOTH_RETAINED_MAX_INFLUENCES


# -- weight helpers used by both the rule and its Auto-Fixer -----------------

def limit_and_normalize(weights: Sequence[tuple[str, float]], limit: int) -> list[tuple[str, float]]:
    """Keep the `limit` strongest influences and make them sum to 1."""

    kept = sorted(((name, float(w)) for name, w in weights if w > WEIGHT_EPSILON and math.isfinite(w)),
                  key=lambda row: (-row[1], row[0]))[:max(1, int(limit))]
    total = sum(w for _name, w in kept)
    if total <= WEIGHT_EPSILON:
        return []
    return [(name, w / total) for name, w in kept]


def remap_to_palette(bone: str, parents: Mapping[str, str | None], palette: Iterable[str]) -> str | None:
    """Walk up the rig from `bone` to the first bone the Part palette holds."""

    allowed = set(palette)
    seen = set()
    current: str | None = bone
    while current is not None and current not in seen:
        if current in allowed:
            return current
        seen.add(current)
        current = parents.get(current)
    return None


#: Chord distance within which a corner still carries its source normal
#: (`_SOURCE_NORMAL_TOLERANCE` in `cdmw/modding/mesh_interchange_identity.py`).
SOURCE_NORMAL_TOLERANCE = 2e-3
#: Chord distance between unit normals `SPLIT_MERGE_MAX_DEGREES` apart.
COPY_NORMAL_TOLERANCE = 2.0 * math.sin(math.radians(SPLIT_MERGE_MAX_DEGREES) / 2.0)


def _unit(values: Sequence[float]) -> tuple[float, ...]:
    length = math.hypot(*values)
    return tuple(v / length for v in values) if length > 1e-12 else tuple(float(v) for v in values)


def split_normal_folds(copies: Sequence[Sequence[float]], source_normal: Sequence[float] | None = None) -> bool:
    """Whether corners sharing one CDMW vertex id fold back into one game vertex.

    Mirrors CDMW's `_split_normal`: a copy that still carries the source
    normal (either facing) wins; otherwise every pair of copies must lie
    within `SPLIT_MERGE_MAX_DEGREES`.
    """

    directions = [_unit(c) for c in copies]
    if source_normal is not None:
        source = _unit(source_normal)
        flipped = tuple(-v for v in source)
        if any(math.dist(d, source) <= SOURCE_NORMAL_TOLERANCE or math.dist(d, flipped) <= SOURCE_NORMAL_TOLERANCE
               for d in directions):
            return True
    return all(math.dist(a, b) <= COPY_NORMAL_TOLERANCE for a in directions for b in directions)


def angle_degrees(a: Sequence[float], b: Sequence[float]) -> float:
    la, lb = math.hypot(*a), math.hypot(*b)
    if la <= 1e-12 or lb <= 1e-12:
        return 0.0
    dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b)) / (la * lb)))
    return math.degrees(math.acos(dot))


# -- the rules ----------------------------------------------------------------

def _finite(rows) -> bool:
    return all(math.isfinite(float(v)) for row in rows for v in row)


def check_part(snapshot: Mapping[str, Any], expected: Mapping[str, Any]) -> list[Finding]:
    """Judge one tagged Part snapshot against its package row."""

    name = str(expected.get("name") or snapshot.get("object") or "Part")
    out: list[Finding] = []
    positions = list(snapshot.get("positions") or [])
    faces = [list(face) for face in snapshot.get("faces") or []]
    count = len(positions)

    if not faces:
        # Blender's glTF exporter leaves such a mesh out, so nothing could be sent for it.
        return [finding("EMPTY_PART", name, f"{name}: no faces are left in this mesh.")]
    if int(snapshot.get("used_materials", 1)) > 1:
        out.append(finding("EXTRA_MATERIAL", name, f"{name}: its faces use {snapshot['used_materials']} materials and "
                                                   "a game Part has one.", count=int(snapshot["used_materials"])))
    bad_positions = [i for i, row in enumerate(positions) if not _finite([row])]
    corner_normals = list(snapshot.get("corner_normals") or [])
    weights = list(snapshot.get("weights") or [[] for _ in positions])
    bad_weights = [i for i, row in enumerate(weights) if not all(math.isfinite(float(w)) for _n, w in row)]
    if bad_positions or not _finite(corner_normals) or bad_weights:
        out.append(finding("NON_FINITE", name, f"{name}: a position, normal or weight is NaN or infinite.",
                           count=len(bad_positions) + len(bad_weights), elements=bad_positions + bad_weights))

    # Identity.
    ids_raw = snapshot.get("vertex_ids")
    expected_count = int(expected.get("vertex_count", -1))
    ids: list[int] | None = None
    if ids_raw is None:
        out.append(finding("ID_MISSING", name, f"{name}: the _CDMW_VERTEX_ID attribute is gone, so CDMW cannot "
                                               "match vertices. Send as Replacement instead."))
    else:
        invalid = [i for i, v in enumerate(ids_raw)
                   if not math.isfinite(float(v)) or abs(float(v) - round(float(v))) > ID_EPSILON
                   or not 0 <= round(float(v)) < max(expected_count, 0)]
        if invalid or len(ids_raw) != count:
            out.append(finding("ID_INVALID", name, f"{name}: {len(invalid)} vertices carry an id outside this Part.",
                               count=len(invalid), elements=invalid))
        else:
            ids = [int(round(float(v))) for v in ids_raw]

    used = set()
    for face in faces:
        used.update(face)
    loose = [i for i in range(count) if i not in used]
    if loose:
        out.append(finding("LOOSE_VERTICES", name, f"{name}: {len(loose)} vertices belong to no face; Blender's "
                                                   "glTF exporter drops them.", count=len(loose), elements=loose))

    if ids is not None:
        id_faces = [[ids[i] for i in face] for face in faces]
        unique_used = {ids[i] for i in used}
        ripped = _ripped_ids(ids, positions, weights)
        if ripped or snapshot.get("mirrored") or (expected.get("topology") and not same_topology(expected, id_faces)) or (
                expected_count >= 0 and len(unique_used) != expected_count):
            out.append(finding("TOPOLOGY_CHANGED", name, f"{name}: vertices or faces were added, deleted or "
                                                         "reconnected. Send as Replacement or to Create New Item."))
        source_normals = snapshot.get("source_normals")
        if source_normals is None:
            source_normals = dict(enumerate(expected.get("source_normals") or ()))
        _check_corner_splits({**snapshot, "source_normals": source_normals}, faces, ids, name, out)

    # Modifiers.
    topology_mods = [m.get("name", m.get("type")) for m in snapshot.get("modifiers") or []
                     if m.get("enabled", True) and m.get("type") in TOPOLOGY_MODIFIERS]
    if topology_mods:
        out.append(finding("MODIFIER_TOPOLOGY", name, f"{name}: generating modifiers are on: "
                                                      + ", ".join(map(str, topology_mods)), count=len(topology_mods)))
    deform_mods = [m.get("name", m.get("type")) for m in snapshot.get("modifiers") or []
                   if m.get("enabled", True) and m.get("type") in DEFORM_MODIFIERS]
    if deform_mods:
        out.append(finding("MODIFIER_NOT_SENT", name, f"{name}: deforming modifiers are not sent unless applied: "
                                                      + ", ".join(map(str, deform_mods)), count=len(deform_mods)))

    # Weights.
    if expected.get("skinned") and not expected.get("weights_omitted"):
        limits = influence_limits_for(expected)
        over = [i for i, row in enumerate(weights) if sum(1 for _n, w in row if w > WEIGHT_EPSILON)
                > vertex_limit(limits, ids[i] if ids is not None and i < len(ids) else None)]
        if over:
            if isinstance(limits, str):
                reason = "each cloth binding keeps 4, other vertices keep 6"
            else:
                reason = "its cloth binding keeps 4" if limits == CLOTH_RETAINED_MAX_INFLUENCES else f"the limit is {limits}"
            out.append(finding("INFLUENCE_LIMIT", name, f"{name}: {len(over)} vertices use more bone influences than "
                                                        f"this Part holds ({reason}).", count=len(over), elements=over))
        zero = [i for i, row in enumerate(weights) if i in used and sum(w for _n, w in row if w > 0) <= WEIGHT_EPSILON]
        if zero:
            out.append(finding("ZERO_WEIGHT", name, f"{name}: {len(zero)} skinned vertices have no weight.",
                               count=len(zero), elements=zero))
        palette = set(expected.get("palette") or ())
        if palette:
            unknown_names = sorted({n for row in weights for n, w in row if w > WEIGHT_EPSILON and n not in palette})
            unknown = [i for i, row in enumerate(weights) if any(w > WEIGHT_EPSILON and n not in palette for n, w in row)]
            if unknown:
                out.append(finding("UNKNOWN_BONE", name, f"{name}: weights reference bones outside this Part's "
                                                         "palette: " + ", ".join(unknown_names[:6]),
                                   count=len(unknown), elements=unknown))

    if snapshot.get("transform_changed"):
        out.append(finding("TRANSFORM_CHANGED", name, f"{name}: the object or armature transform is not applied."))
    active_keys = [k.get("name") for k in snapshot.get("shape_keys") or [] if abs(float(k.get("value", 0.0))) > 1e-6]
    if active_keys:
        out.append(finding("SHAPE_KEY_ACTIVE", name, f"{name}: only the Basis shape is sent; active keys: "
                                                     + ", ".join(map(str, active_keys)), count=len(active_keys)))
    if snapshot.get("normals_edited"):
        out.append(finding("NORMALS_EDITED", name, f"{name}: authored normals changed."))
    unreturned = list(snapshot.get("unreturned") or ())
    if unreturned:
        out.append(finding("NOT_RETURNED", name, f"{name}: these channels stay in Blender: " + ", ".join(unreturned)))
    return out


def _ripped_ids(ids: Sequence[int], positions: Sequence[Sequence[float]], weights: Sequence[Sequence]) -> list[int]:
    """Ids carried by several vertices that no longer agree in position or weights.

    CDMW folds copies of one id only when they differ in their normal
    (`collapse_split_vertices`); a ripped or duplicated vertex that moved is
    new geometry, even though its id and the face signature look unchanged.
    """

    first: dict[int, int] = {}
    ripped = set()
    for index, vid in enumerate(ids):
        if vid not in first:
            first[vid] = index
            continue
        other = first[vid]
        if any(abs(float(a) - float(b)) > 1e-6 for a, b in zip(positions[index], positions[other])):
            ripped.add(vid)
            continue
        if index < len(weights) and other < len(weights):
            left = {n: round(float(w), 5) for n, w in weights[index] if w > WEIGHT_EPSILON}
            right = {n: round(float(w), 5) for n, w in weights[other] if w > WEIGHT_EPSILON}
            if left != right:
                ripped.add(vid)
    return sorted(ripped)


def _check_corner_splits(snapshot, faces, ids, name, out) -> None:
    corner_normals = list(snapshot.get("corner_normals") or [])
    corner_uvs = list(snapshot.get("corner_uvs") or [])
    normals_by_id: dict[int, list[Sequence[float]]] = {}
    uvs_by_id: dict[int, list[Sequence[float]]] = {}
    corner = 0
    for face in faces:
        for vertex in face:
            vid = ids[vertex]
            if corner < len(corner_normals):
                normals_by_id.setdefault(vid, []).append(corner_normals[corner])
            if corner < len(corner_uvs):
                uvs_by_id.setdefault(vid, []).append(corner_uvs[corner])
            corner += 1
    source_normals = snapshot.get("source_normals") or {}
    hard = [vid for vid, rows in normals_by_id.items()
            if len(rows) > 1 and not split_normal_folds(rows, source_normals.get(vid))]
    if hard:
        out.append(finding("HARD_EDGE", name, f"{name}: {len(hard)} vertices have corners more than "
                                              f"{SPLIT_MERGE_MAX_DEGREES:g} degrees apart, a hard edge the game mesh "
                                              "cannot hold.", count=len(hard), elements=sorted(hard)))
    seams = [vid for vid, rows in uvs_by_id.items()
             if len(rows) > 1 and any(abs(a - b) > UV_EPSILON for other in rows[1:] for a, b in zip(rows[0], other))]
    if seams:
        out.append(finding("UV_SEAM_ADDED", name, f"{name}: {len(seams)} vertices were split across UV islands.",
                           count=len(seams), elements=sorted(seams)))


def check_scene(snapshots: Sequence[Mapping[str, Any]], package_parts: Sequence[Mapping[str, Any]],
                *, extra_objects: Sequence[str] = (), dirty_only: Iterable[str] | None = None) -> list[Finding]:
    """Judge every tagged Part against the package, plus scene-level identity.

    `snapshots` rows carry `asset_id` and `part_index`; `package_parts` rows
    carry the same keys plus the package facts. `dirty_only`, when given,
    limits per-Part rules to those asset ids (worn-set selective return).
    """

    out: list[Finding] = []
    dirty = set(dirty_only) if dirty_only is not None else None
    by_key: dict[tuple[str, int], list[Mapping[str, Any]]] = {}
    for snap in snapshots:
        by_key.setdefault((str(snap.get("asset_id", "")), int(snap.get("part_index", -1))), []).append(snap)
    piece_of = {(str(p.get("asset_id", "")), int(p.get("part_index", -1))): str(p.get("piece") or p.get("asset_id", ""))
                for p in package_parts}
    for part in package_parts:
        key = (str(part.get("asset_id", "")), int(part.get("part_index", -1)))
        label = str(part.get("name") or f"Part {key[1]}")
        # A worn set returns only its dirty pieces; `dirty_only` names pieces (or assets).
        if dirty is not None and piece_of[key] not in dirty:
            continue
        rows = by_key.pop(key, [])
        if not rows:
            out.append(finding("PART_MISSING", label, f"{label}: the Part was deleted or lost its CDMW tag."))
            continue
        if len(rows) > 1:
            out.append(finding("PART_DUPLICATED", label, f"{label}: {len(rows)} objects carry this Part's tag.",
                               count=len(rows)))
            continue
        out.extend(check_part(rows[0], part))
    for (asset, index), rows in by_key.items():
        if dirty is not None and piece_of.get((asset, index), asset) not in dirty:
            continue
        label = str(rows[0].get("object") or f"Part {index}")
        out.append(finding("PART_DUPLICATED", label, f"{label}: tagged for a Part the package does not have."))
    for name in extra_objects:
        out.append(finding("EXTRA_OBJECT", str(name), f"{name}: untagged objects are not sent."))
    return out


def blocking(findings: Iterable[Finding], route: str) -> list[Finding]:
    return [f for f in findings if f.severity == BLOCK and route in f.blocks]


def summarize(findings: Iterable[Finding], route: str) -> dict[str, Any]:
    rows = list(findings)
    blocked = blocking(rows, route)
    return {"route": route, "blocked": bool(blocked), "findings": [f.as_dict() for f in rows],
            "blocking_codes": sorted({f.code for f in blocked})}


FRIENDLY_EXPLANATIONS: dict[str, str] = {
    "ID_MISSING": "CDMW cannot tell the vertices of this mesh apart any more, so it goes back as a full replacement.",
    "ID_INVALID": "The vertices of this mesh are not the ones CDMW sent, so it goes back as a full replacement.",
    "PART_MISSING": "A mesh of this piece was deleted, so it goes back as a full replacement.",
    "EMPTY_PART": "No faces are left in this mesh. Delete the object to leave the part out.",
    "EXTRA_MATERIAL": "This mesh uses more than one material and the game part has one, so it goes back as a full "
                      "replacement.",
    "PART_DUPLICATED": "Two meshes stand for the same part. Fix keeps the second one as an added mesh.",
    "TOPOLOGY_CHANGED": "Vertices or faces were added or removed, so it goes back as a full replacement.",
    "MODIFIER_TOPOLOGY": "Modifiers that change the shape are not applied yet.",
    "HARD_EDGE": "The game file cannot hold the sharp edges along these UV seams. Fix makes them smooth.",
    "UV_SEAM_ADDED": "The UV seams changed, so it goes back as a full replacement. Undo that to avoid it.",
    "INFLUENCE_LIMIT": "Some vertices follow more bones than the game allows (6, or 4 on cloth). Fix keeps the strongest ones.",
    "ZERO_WEIGHT": "Some vertices follow no bone and would stay behind in the game. Click Fix, or copy the weights "
                   "from another mesh.",
    "UNKNOWN_BONE": "Some weights belong to bones this piece does not use in the game. Fix moves them to bones it has.",
    "NON_FINITE": "Some vertices have no valid position. Fix repairs them.",
    "LOOSE_VERTICES": "Some vertices belong to no face. Fix deletes them.",
    "MODIFIER_NOT_SENT": "Modifiers that bend the shape are not applied yet, so CDMW would not get them.",
    "TRANSFORM_CHANGED": "The object was moved, turned or scaled as a whole. Fix moves that into the mesh.",
    "SHAPE_KEY_ACTIVE": "A shape key is on but not baked into the mesh, so CDMW would not get it.",
}


def plain_explanation(item: Mapping[str, Any] | Finding, *, translate=None) -> str:
    """Short plain-English artist explanation without internal diagnostic jargon."""

    code = item.code if isinstance(item, Finding) else str(item.get("code", "") or "")
    part = item.part if isinstance(item, Finding) else str(item.get("part", "") or "")
    msg = item.message if isinstance(item, Finding) else str(item.get("message", "") or "")
    friendly = FRIENDLY_EXPLANATIONS.get(code)
    if friendly:
        text = translate(friendly) if callable(translate) else friendly
        return f"{part}: {text}" if part else text
    return msg


__all__ = [
    "BLOCK", "CLOTH_RETAINED_MAX_INFLUENCES", "DEFORM_MODIFIERS", "DISCARDING_FIXERS", "FRIENDLY_EXPLANATIONS", "Finding",
    "INFO", "ORDINARY_MAX_INFLUENCES", "COPY_NORMAL_TOLERANCE", "RULES", "SOURCE_NORMAL_TOLERANCE",
    "SPLIT_MERGE_MAX_DEGREES", "TOPOLOGY_MODIFIERS", "WARN", "angle_degrees", "blocking", "canonical_face",
    "check_part", "check_scene", "finding", "limit_and_normalize", "max_influences_for",
    "influence_limits_for", "vertex_limit",
    "plain_explanation", "remap_to_palette", "split_normal_folds", "summarize", "topology_signature",
    "repeated_triangles", "same_topology", "topology_record",
    "triangulate",
]
