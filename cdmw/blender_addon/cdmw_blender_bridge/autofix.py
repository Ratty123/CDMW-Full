"""One-click Auto-Fixers for the Send checks.

`run_fixer` does the work; `ui.CDMW_OT_autofix` wraps it in an operator
registered with `UNDO`, so each click is one Undo step in Blender.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

import bmesh
import bpy
from mathutils import Matrix, Vector

from .core import checks

FIXERS = (
    "limit_weights", "assign_nearest_weight", "remap_unknown_bones", "smooth_seam_normals", "delete_loose_vertices",
    "apply_transforms", "bake_shape_keys", "reset_shape_keys", "apply_topology_modifiers",
    "remove_topology_modifiers", "apply_deforming_modifiers", "remove_deforming_modifiers",
    "sanitize_non_finite", "detach_duplicate_tags",
)
#: Fixers that delete something and need the user's explicit confirmation first.
CONFIRM_FIXERS = frozenset({"delete_loose_vertices", "remove_topology_modifiers", "remove_deforming_modifiers"})
_IDENTITY_TAG_KEYS = (
    "cdmw_link_id",
    "cdmw_generation",
    "cdmw_asset_id",
    "cdmw_part_index",
    "cdmw_role",
    "cdmw_node_name",
    "cdmw_mesh_name",
    "cdmw_piece",
    "cdmw_matrix",
    "cdmw_original",
)


def _row(obj, package: Mapping[str, Any]) -> Mapping[str, Any]:
    for row in package.get("parts", ()):
        if str(row.get("asset_id")) == str(obj.get("cdmw_asset_id")) and int(row.get("part_index", -1)) == int(
                obj.get("cdmw_part_index", -2)):
            return row
    return {}


def _deform_groups(obj) -> dict[int, str]:
    armature = obj.find_armature()
    deform = {bone.name for bone in armature.data.bones if bone.use_deform} if armature else None
    return {g.index: g.name for g in obj.vertex_groups if deform is None or g.name in deform}


def _vertex_weights(obj, vertex, groups) -> list[tuple[str, float]]:
    return [(groups[g.group], float(g.weight)) for g in vertex.groups if g.group in groups and g.weight > 0.0]


def _set_vertex_weights(obj, index: int, rows: Iterable[tuple[str, float]], groups: Mapping[int, str]) -> None:
    for group_index in list(groups):
        obj.vertex_groups[group_index].remove([index])
    for name, weight in rows:
        group = obj.vertex_groups.get(name) or obj.vertex_groups.new(name=name)
        group.add([index], float(weight), "REPLACE")


def limit_weights(obj, package) -> int:
    from .rig_tools import vertex_limits

    row = _row(obj, package)
    limits = vertex_limits(obj, row, checks.ORDINARY_MAX_INFLUENCES)
    groups = _deform_groups(obj)
    changed = 0
    for vertex in obj.data.vertices:
        limit = limits[vertex.index]
        current = _vertex_weights(obj, vertex, groups)
        if len([w for _n, w in current if w > checks.WEIGHT_EPSILON]) <= limit:
            continue
        _set_vertex_weights(obj, vertex.index, checks.limit_and_normalize(current, limit), groups)
        changed += 1
    return changed


def _world_co(obj, local_co):
    vec = Vector(local_co)
    matrix = getattr(obj, "matrix_world", None)
    if matrix is not None:
        try:
            return Vector(matrix @ vec)
        except Exception:  # noqa: BLE001
            pass
    return vec


def assign_nearest_weight(obj, package, *, sibling_objects: Iterable = ()) -> int:
    siblings = [s for s in sibling_objects if s is not obj]
    if hasattr(obj, "find_armature") and obj.find_armature() is None and siblings and hasattr(obj, "modifiers"):
        sibling_arm = next(
            (s.find_armature() for s in siblings if hasattr(s, "find_armature") and s.find_armature() is not None),
            None,
        )
        if sibling_arm is not None:
            arm_mod = next((m for m in obj.modifiers if getattr(m, "type", "") == "ARMATURE"), None)
            if arm_mod is None:
                arm_mod = obj.modifiers.new(name="Armature", type="ARMATURE")
            arm_mod.object = sibling_arm
    groups = _deform_groups(obj)
    weighted = {v.index: _vertex_weights(obj, v, groups) for v in obj.data.vertices}
    donors = [i for i, rows in weighted.items() if sum(w for _n, w in rows) > checks.WEIGHT_EPSILON]
    sibling_donors: list[tuple[Any, list[tuple[str, float]]]] = []
    if not donors and siblings:
        for sib in siblings:
            sib_groups = _deform_groups(sib)
            for v in sib.data.vertices:
                sib_rows = _vertex_weights(sib, v, sib_groups)
                if sum(w for _n, w in sib_rows) > checks.WEIGHT_EPSILON:
                    sibling_donors.append((_world_co(sib, v.co), sib_rows))
    row = _row(obj, package)
    palette = list(row.get("palette") or [])
    if not palette:
        palette = list(
            dict.fromkeys(
                str(b)
                for part_row in package.get("parts", ())
                for b in (part_row.get("palette") or ())
            )
        )
    changed = 0
    for index, rows in weighted.items():
        if sum(w for _n, w in rows) > checks.WEIGHT_EPSILON:
            continue
        co = obj.data.vertices[index].co
        if donors:
            nearest = min(donors, key=lambda d: (obj.data.vertices[d].co - co).length_squared)
            new_rows = weighted[nearest]
        elif sibling_donors:
            wco = _world_co(obj, co)
            _donor_co, new_rows = min(sibling_donors, key=lambda item: (item[0] - wco).length_squared)
        elif palette:
            new_rows = [(palette[0], 1.0)]
        else:
            continue
        _set_vertex_weights(obj, index, new_rows, groups)
        changed += 1
    return changed


def _package_palette(obj, package: Mapping[str, Any]) -> list[str]:
    row = _row(obj, package)
    palette = [str(b) for b in (row.get("palette") or ()) if str(b)]
    if palette:
        return palette
    from_parts = list(
        dict.fromkeys(
            str(b)
            for part_row in package.get("parts", ())
            for b in (part_row.get("palette") or ())
            if str(b)
        )
    )
    if from_parts:
        return from_parts
    return [str(b) for b in (package.get("rig_bones") or ()) if str(b)]


def remap_unknown_bones(obj, package, *, sibling_objects: Iterable = ()) -> int:
    palette = _package_palette(obj, package)
    if not palette:
        return 0
    sibling_arm = next(
        (
            s.find_armature()
            for s in sibling_objects
            if s is not obj and hasattr(s, "find_armature") and s.find_armature() is not None
        ),
        None,
    )
    own_arm = obj.find_armature() if hasattr(obj, "find_armature") else None
    armature = sibling_arm or own_arm
    palette_set = set(palette)
    changed = 0
    if sibling_arm is not None and own_arm is not sibling_arm and hasattr(obj, "modifiers"):
        sib_bones = {b.name for b in getattr(getattr(sibling_arm, "data", None), "bones", ()) or ()}
        if not sib_bones or any(name in sib_bones for name in palette_set):
            arm_mod = next((m for m in obj.modifiers if getattr(m, "type", "") == "ARMATURE"), None)
            if arm_mod is None:
                arm_mod = obj.modifiers.new(name="Armature", type="ARMATURE")
            if getattr(arm_mod, "object", None) is not sibling_arm:
                arm_mod.object = sibling_arm
                changed += 1
            if getattr(obj, "parent", None) is not None and getattr(obj.parent, "type", "") == "ARMATURE" and obj.parent is not sibling_arm:
                try:
                    world_mtx = obj.matrix_world.copy()
                    obj.parent = sibling_arm
                    if hasattr(obj, "matrix_parent_inverse"):
                        obj.matrix_parent_inverse = sibling_arm.matrix_world.inverted()
                    obj.matrix_world = world_mtx
                except Exception:  # noqa: BLE001
                    obj.parent = sibling_arm
                changed += 1
    parents = {bone.name: (bone.parent.name if bone.parent else None) for bone in armature.data.bones} if armature else {}
    groups = _deform_groups(obj)
    for vertex in obj.data.vertices:
        rows = _vertex_weights(obj, vertex, groups)
        if not rows or all(name in palette_set for name, _w in rows):
            continue
        merged: dict[str, float] = {}
        for name, weight in rows:
            if name in palette_set:
                target = name
            else:
                target = checks.remap_to_palette(name, parents, palette) if parents else None
                if target is None:
                    target = palette[0]
            merged[target] = merged.get(target, 0.0) + weight
        _set_vertex_weights(obj, vertex.index, sorted(merged.items()), groups)
        changed += 1
    return changed


def smooth_seam_normals(obj, package) -> int:
    """Average the corners of each vertex id whose split cannot fold back."""

    mesh = obj.data
    attribute = mesh.attributes.get("_CDMW_VERTEX_ID")
    if attribute is None:
        return 0
    ids = [int(round(d.value)) for d in attribute.data]
    corner_normals = [Vector(n.vector) for n in mesh.corner_normals]
    by_id: dict[int, list[int]] = {}
    for loop in mesh.loops:
        by_id.setdefault(ids[loop.vertex_index], []).append(loop.index)
    row = _row(obj, package)
    source = row.get("source_normals") or []
    changed = 0
    for vid, loops in by_id.items():
        # Transform Blender Z-up normals (x, y, z) to glTF Y-up (x, z, -y) to match source_normals.
        copies = [(corner_normals[i].x, corner_normals[i].z, -corner_normals[i].y) for i in loops]
        if len(loops) < 2 or checks.split_normal_folds(copies, source[vid] if vid < len(source) else None):
            continue
        mean = sum((corner_normals[i] for i in loops), Vector()).normalized()
        for i in loops:
            corner_normals[i] = mean
        changed += 1
    if changed:
        mesh.normals_split_custom_set([tuple(n) for n in corner_normals])
        mesh.update()
    return changed


def delete_loose_vertices(obj, package) -> int:
    mesh = bmesh.new()
    mesh.from_mesh(obj.data)
    loose = [v for v in mesh.verts if not v.link_faces]
    count = len(loose)
    if loose:
        bmesh.ops.delete(mesh, geom=loose, context="VERTS")
        mesh.to_mesh(obj.data)
        obj.data.update()
    mesh.free()
    return count


def _ensure_single_user_mesh(obj) -> None:
    mesh = getattr(obj, "data", None)
    if mesh is not None and getattr(mesh, "users", 1) > 1 and callable(getattr(mesh, "copy", None)):
        obj.data = mesh.copy()


def apply_transforms(obj, package) -> int:
    """Bake unapplied transforms into the mesh; keep any sent `cdmw_matrix` baseline."""

    baseline = list(obj.get("cdmw_matrix", []))
    if len(baseline) == 16:
        sent = Matrix([baseline[i * 4:(i + 1) * 4] for i in range(4)])
        delta = sent.inverted() @ obj.matrix_world
        if all(abs(delta[r][c] - (1.0 if r == c else 0.0)) <= 1e-6 for r in range(4) for c in range(4)):
            return 0
        _ensure_single_user_mesh(obj)
        obj.data.transform(delta)
        if delta.determinant() < 0.0 and callable(getattr(obj.data, "flip_normals", None)):
            obj.data.flip_normals()
        obj.matrix_world = sent
        obj.data.update()
        return 1
    local_mtx = getattr(obj, "matrix_local", None)
    if local_mtx is None:
        return 0
    if all(abs(local_mtx[r][c] - (1.0 if r == c else 0.0)) <= 1e-6 for r in range(4) for c in range(4)):
        return 0
    _ensure_single_user_mesh(obj)
    obj.data.transform(local_mtx.copy())
    if local_mtx.determinant() < 0.0 and callable(getattr(obj.data, "flip_normals", None)):
        obj.data.flip_normals()
    if getattr(obj, "parent", None) is not None and hasattr(obj, "matrix_parent_inverse"):
        obj.matrix_parent_inverse = Matrix.Identity(4)
        obj.matrix_basis = Matrix.Identity(4)
    else:
        obj.matrix_local = Matrix.Identity(4)
    obj.data.update()
    return 1


def bake_shape_keys(obj, package) -> int:
    """Make the shape on screen the real shape, then drop the keys that made it.

    Keys that are off keep their own offset, so they still work on the new shape.
    """

    import numpy as np

    keys = obj.data.shape_keys
    active = [k.name for k in keys.key_blocks[1:] if abs(k.value) > 1e-6 and not k.mute] if keys is not None else []
    if not active:
        return 0
    _ensure_single_user_mesh(obj)
    mesh = obj.data
    size = len(mesh.vertices) * 3

    def read(block):
        values = np.empty(size, dtype=np.float32)
        block.data.foreach_get("co", values)
        return values

    mix = obj.shape_key_add(name="CDMW mix", from_mix=True)
    shape = read(mix)
    obj.shape_key_remove(mix)
    blocks = mesh.shape_keys.key_blocks
    offset = shape - read(blocks[0])
    for block in blocks:
        if block.name not in active:
            block.data.foreach_set("co", read(block) + offset)
    for name in active:
        obj.shape_key_remove(blocks[name])
    if len(blocks) == 1:
        obj.shape_key_clear()
    mesh.vertices.foreach_set("co", shape)
    mesh.update()
    return len(active)


def reset_shape_keys(obj, package) -> int:
    """Switch every shape key off, which throws the shape on screen away."""

    keys = obj.data.shape_keys
    if keys is None:
        return 0
    changed = 0
    for block in keys.key_blocks[1:]:
        if abs(block.value) > 1e-6:
            block.value = 0.0
            changed += 1
    return changed


def _apply_modifiers(obj, names: Iterable[str]) -> None:
    from .blender_io import _rest_pose

    _ensure_single_user_mesh(obj)
    with _rest_pose([obj]), bpy.context.temp_override(object=obj, active_object=obj, selected_objects=[obj]):
        for name in names:
            obj.modifiers[name].show_viewport = True
            if "FINISHED" not in bpy.ops.object.modifier_apply(modifier=name):
                raise RuntimeError(f"Blender could not apply the {name} modifier on {obj.name}.")


def apply_topology_modifiers(obj, package) -> int:
    """Apply every modifier that is on, in the order they are stacked, keeping what is on screen."""

    enabled = [m for m in obj.modifiers if m.type != "ARMATURE" and (m.show_viewport or m.show_render)]
    if not any(m.type in checks.TOPOLOGY_MODIFIERS for m in enabled):
        return 0
    if obj.data.shape_keys is not None:
        # Blender applies no geometry modifier while shape keys exist.
        bake_shape_keys(obj, package)
        if obj.data.shape_keys is not None:
            obj.shape_key_clear()
    names = [m.name for m in enabled]
    _apply_modifiers(obj, names)
    return len(names)


def _remove_modifiers(obj, kinds: frozenset[str]) -> int:
    doomed = [m for m in obj.modifiers if m.type in kinds and (m.show_viewport or m.show_render)]
    for modifier in doomed:
        obj.modifiers.remove(modifier)
    return len(doomed)


def remove_topology_modifiers(obj, package) -> int:
    return _remove_modifiers(obj, checks.TOPOLOGY_MODIFIERS)


def remove_deforming_modifiers(obj, package) -> int:
    return _remove_modifiers(obj, checks.DEFORM_MODIFIERS)


def apply_deforming_modifiers(obj, package) -> int:
    names = [m.name for m in obj.modifiers if m.type in checks.DEFORM_MODIFIERS and (m.show_viewport or m.show_render)]
    if names:
        _apply_modifiers(obj, names)
    return len(names)


def sanitize_non_finite(obj, package) -> int:
    changed = 0
    for vertex in obj.data.vertices:
        if not all(math.isfinite(c) for c in vertex.co):
            vertex.co = Vector([c if math.isfinite(c) else 0.0 for c in vertex.co])
            changed += 1
    groups = _deform_groups(obj)
    for vertex in obj.data.vertices:
        rows = _vertex_weights(obj, vertex, groups)
        if any(not math.isfinite(w) for _n, w in rows):
            _set_vertex_weights(obj, vertex.index, [(n, w) for n, w in rows if math.isfinite(w)], groups)
            changed += 1
    obj.data.update()
    return changed


def detach_duplicate_tags(objects: Iterable, package: Mapping[str, Any]) -> dict[str, int]:
    """Detach duplicate `cdmw_part_index` identity tags (from Shift+D) while keeping materials & provenance."""

    known_keys = {
        (str(row.get("asset_id") or ""), int(row.get("part_index", -1)))
        for row in package.get("parts", ())
    }
    known_assets = {aid for aid, _pidx in known_keys if aid}
    target_link_id = str(package.get("_target_link_id") or "")
    groups: dict[tuple[str, str, int], list[Any]] = {}
    for obj in objects:
        if "cdmw_part_index" not in obj.keys():
            continue
        key = (
            str(obj.get("cdmw_link_id") or ""),
            str(obj.get("cdmw_asset_id") or ""),
            int(obj.get("cdmw_part_index", -1)),
        )
        groups.setdefault(key, []).append(obj)

    changed: dict[str, int] = {}
    for (lid, aid, pidx), group in groups.items():
        same_target_asset = bool(known_keys) and aid in known_assets and (not target_link_id or lid == target_link_id)
        if same_target_asset and (aid, pidx) not in known_keys:
            to_strip = list(group)
        elif len(group) > 1:
            keeper = next(
                (
                    o for o in group
                    if str(o.get("cdmw_node_name") or "") and str(o.name) == str(o.get("cdmw_node_name"))
                ),
                None,
            )
            if keeper is None:
                keeper = next(
                    (o for o in group if not (len(str(o.name)) > 4 and str(o.name)[-4] == "." and str(o.name)[-3:].isdigit())),
                    group[0],
                )
            to_strip = [o for o in group if o is not keeper]
        else:
            continue
        for obj in to_strip:
            removed = 0
            for tag_key in _IDENTITY_TAG_KEYS:
                if tag_key in obj.keys():
                    del obj[tag_key]
                    removed += 1
            if removed:
                changed[obj.name] = changed.get(obj.name, 0) + 1
    return changed


def run_fixer(fixer: str, objects: Iterable, package: Mapping[str, Any], *, confirmed: bool = False) -> dict[str, Any]:
    if fixer not in FIXERS:
        raise ValueError(f"Unknown Auto-Fixer {fixer!r}")
    if fixer in CONFIRM_FIXERS and not confirmed:
        raise PermissionError(f"{fixer} deletes geometry or modifiers; confirm it first.")
    if bpy.context.mode != "OBJECT" and bpy.ops.object.mode_set.poll():
        bpy.ops.object.mode_set(mode="OBJECT")
    targets = list(objects)
    if fixer == "detach_duplicate_tags":
        changed = detach_duplicate_tags(targets, package)
        return {"fixer": fixer, "changed": changed, "total": sum(changed.values())}
    function = globals()[fixer]
    if fixer in {"assign_nearest_weight", "remap_unknown_bones"}:
        changed = {obj.name: function(obj, package, sibling_objects=targets) for obj in targets}
    else:
        changed = {obj.name: function(obj, package) for obj in targets}
    return {"fixer": fixer, "changed": changed, "total": sum(changed.values())}


__all__ = ["CONFIRM_FIXERS", "FIXERS", "run_fixer"]
