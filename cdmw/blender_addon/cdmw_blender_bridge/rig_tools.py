"""Blender-native rigging, weight transfer, 6/4-bone limiting, and mirroring helpers.

Called by `ui.py` operators registered with `UNDO`. Pure Blender + `core.checks`;
never imports `cdmw`.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterable, Mapping

import bpy
from mathutils import Vector, kdtree

from .core import checks, glb_verify
from .i18n import tr


def selected_meshes(context) -> list:
    view_objs = getattr(getattr(context, "view_layer", None), "objects", None)
    selected = [
        obj for obj in getattr(context, "selected_objects", ()) or ()
        if getattr(obj, "type", "") == "MESH" and not obj.get("cdmw_reference")
    ]
    if selected:
        return selected
    active = getattr(view_objs, "active", None)
    if active is not None and getattr(active, "type", "") == "MESH" and not active.get("cdmw_reference"):
        return [active]
    return []


def find_target_armature(context, meshes: Iterable = ()):
    active = getattr(getattr(context, "view_layer", None), "objects", None)
    active_obj = getattr(active, "active", None)
    if active_obj is not None and getattr(active_obj, "type", "") == "ARMATURE" and not active_obj.get("cdmw_reference"):
        return active_obj
    for obj in getattr(context, "selected_objects", ()) or ():
        if getattr(obj, "type", "") == "ARMATURE" and not obj.get("cdmw_reference"):
            return obj
    for mesh in meshes:
        arm = mesh.find_armature() if hasattr(mesh, "find_armature") else None
        if arm is not None and not arm.get("cdmw_reference"):
            return arm
        if getattr(mesh, "parent", None) is not None and getattr(mesh.parent, "type", "") == "ARMATURE":
            return mesh.parent
    rigs = [o for o in bpy.data.objects if getattr(o, "type", "") == "ARMATURE" and not o.get("cdmw_reference")]
    return rigs[0] if len(rigs) == 1 else (next((r for r in rigs if r.get("cdmw_rig")), None) or (rigs[0] if rigs else None))


def can_give_weights(obj) -> bool:
    """Whether `obj` can be copied from: a weighted mesh that is not the see-through original."""

    return (getattr(obj, "type", "") == "MESH" and len(getattr(obj, "vertex_groups", ())) > 0
            and obj.get("cdmw_ghost") is None)


def _world_box(objects: Iterable) -> tuple[list[float], list[float]] | None:
    points = [obj.matrix_world @ Vector(corner) for obj in objects for corner in getattr(obj, "bound_box", ())]
    if not points:
        return None
    return [min(p[axis] for p in points) for axis in range(3)], [max(p[axis] for p in points) for axis in range(3)]


def _covering(candidates: list, targets: list):
    """The candidate whose box covers most of the targets; the nearest one when several do."""

    if len(candidates) < 2:
        return candidates[0] if candidates else None
    box = _world_box(targets)
    if box is None:
        return candidates[0]
    low, high = box

    def score(obj) -> tuple[float, float]:
        theirs = _world_box([obj])
        if theirs is None:
            return 0.0, float("-inf")
        covered = 1.0
        for axis in range(3):
            size = max(high[axis] - low[axis], 1e-6)
            shared = min(high[axis], theirs[1][axis] + 0.02) - max(low[axis], theirs[0][axis] - 0.02)
            covered *= max(0.0, min(1.0, shared / size))
        apart = sum(((low[a] + high[a]) - (theirs[0][a] + theirs[1][a])) ** 2 for a in range(3))
        return round(covered, 2), -apart

    return max(candidates, key=score)


def find_donor_mesh(context, targets: Iterable):
    """What to copy weights from when nothing was picked: the reference body, else another game piece.

    A game piece already has its own weights, so only the body may replace those unasked.
    """

    target_list = list(targets)
    others = [o for o in bpy.data.objects if can_give_weights(o) and o not in target_list]
    body = [o for o in others if o.get("cdmw_reference")]
    if not body and any("cdmw_part_index" in o.keys() for o in target_list):
        return None
    return _covering(body, target_list) or _covering([o for o in others if "cdmw_part_index" in o.keys()], target_list)


def weight_transfer_pair(context, picked=None) -> tuple[list, Any]:
    """`(meshes that receive weights, mesh they are copied from)` for the current selection.

    A picked source always wins. With exactly two meshes selected the active one receives the
    other one's weights. Otherwise every selected mesh receives them from the body underneath.
    """

    selected = selected_meshes(context)
    if picked is not None and can_give_weights(picked):
        return [obj for obj in selected if obj is not picked], picked
    active = getattr(getattr(getattr(context, "view_layer", None), "objects", None), "active", None)
    if len(selected) == 2 and active in selected:
        other = selected[0] if selected[1] is active else selected[1]
        if can_give_weights(other):
            return [active], other
    return selected, find_donor_mesh(context, selected)


def _part_for_object(obj, package: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(package, Mapping) or "cdmw_part_index" not in obj.keys():
        return {}
    aid = str(obj.get("cdmw_asset_id", "") or "")
    pidx = int(obj.get("cdmw_part_index", -1))
    for row in package.get("parts", ()) or ():
        if str(row.get("asset_id", "")) == aid and int(row.get("part_index", -1)) == pidx:
            return row
    return {}


def palette_for_object(obj, package: Mapping[str, Any] | None) -> list[str] | None:
    return list(_part_for_object(obj, package).get("palette") or ()) or None


def influence_caps(objects: Iterable, package: Mapping[str, Any] | None) -> list[int]:
    caps = set()
    for obj in objects:
        limits = checks.influence_limits_for(_part_for_object(obj, package))
        if isinstance(limits, int):
            caps.add(limits)
        else:
            caps.update((checks.CLOTH_RETAINED_MAX_INFLUENCES, checks.ORDINARY_MAX_INFLUENCES))
    return sorted(caps) or [checks.ORDINARY_MAX_INFLUENCES]


def max_influences_for_object(obj, package: Mapping[str, Any] | None) -> int:
    return max(influence_caps([obj], package))


def vertex_limits(obj, part: Mapping[str, Any], maximum: int) -> list[int]:
    """Return one cap per Blender vertex. Split vertices share their source cap."""
    data = obj.data
    if not part:
        return [maximum] * len(data.vertices)
    limits = checks.influence_limits_for(part)
    if isinstance(limits, str):
        ids = data.attributes.get(glb_verify.VERTEX_ID_ATTRIBUTE)
        if (ids is not None and ids.domain == "POINT" and ids.data_type in {"FLOAT", "INT"}
                and len(ids.data) == len(data.vertices)):
            return [min(maximum, checks.vertex_limit(limits, row.value)) for row in ids.data]
    return [min(maximum, checks.max_influences_for(part))] * len(data.vertices)


def _bone_parents(armature) -> dict[str, str | None]:
    if armature is None or getattr(armature, "type", "") != "ARMATURE" or armature.data is None:
        return {}
    return {b.name: (b.parent.name if b.parent is not None else None) for b in armature.data.bones}


def _ensure_object_mode() -> None:
    obj = getattr(bpy.context, "object", None)
    if obj is not None and getattr(obj, "mode", "OBJECT") != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")


@contextmanager
def _kept_selection():
    """Give the artist's selection and active object back after a tool that moves them."""

    view_objects = bpy.context.view_layer.objects
    selected = [obj for obj in view_objects if obj.select_get()]
    active = view_objects.active
    try:
        yield
    finally:
        for obj in view_objects:
            obj.select_set(obj in selected)
        view_objects.active = active


def clean_and_limit_weights(
    meshes: Iterable,
    *,
    max_influences: int = 6,
    palette: list[str] | None = None,
    armature=None,
    threshold: float = 1e-4,
    package: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """Clamp per-vertex weights to `max_influences`, normalize, and optionally remap onto `palette`."""

    cleaned_verts = 0
    removed_groups = 0
    parent_map = _bone_parents(armature)
    for obj in meshes:
        if getattr(obj, "type", "") != "MESH" or obj.data is None:
            continue
        arm = armature or (obj.find_armature() if hasattr(obj, "find_armature") else None)
        obj_parents = _bone_parents(arm) if arm is not None else parent_map
        part = _part_for_object(obj, package)
        pal_list = list(palette or part.get("palette") or ()) or None
        limits = vertex_limits(obj, part, int(max_influences))

        idx_to_name = {vg.index: vg.name for vg in obj.vertex_groups}
        remap: dict[str, str | None] = {}
        if pal_list is not None:
            pal_set = set(pal_list)
            for vg in list(obj.vertex_groups):
                if vg.name not in pal_set:
                    mapped = checks.remap_to_palette(vg.name, obj_parents, pal_list) if obj_parents else None
                    remap[vg.name] = mapped
                    if mapped and vg.name != mapped and obj.vertex_groups.get(mapped) is None:
                        obj.vertex_groups.new(name=mapped)

        for vert in obj.data.vertices:
            merged: dict[str, float] = {}
            had_entries = False
            for elem in vert.groups:
                had_entries = True
                gname = idx_to_name.get(elem.group, "")
                if not gname:
                    continue
                if pal_list is not None and gname in remap:
                    target_name = remap[gname]
                    if not target_name:
                        continue
                    gname = target_name
                if elem.weight >= threshold:
                    merged[gname] = merged.get(gname, 0.0) + float(elem.weight)
            if not had_entries and not merged:
                continue
            prev_groups = [elem.group for elem in vert.groups]
            limited = checks.limit_and_normalize(sorted(merged.items()), limits[vert.index])
            keep_names = {gname for gname, _weight in limited}
            for gid in prev_groups:
                gname = idx_to_name.get(gid)
                if gname and gname not in keep_names:
                    vg = obj.vertex_groups.get(gname)
                    if vg is not None:
                        vg.remove([vert.index])
            for gname, weight in limited:
                vg = obj.vertex_groups.get(gname)
                if vg is None:
                    vg = obj.vertex_groups.new(name=gname)
                    idx_to_name[vg.index] = vg.name
                vg.add([vert.index], float(weight), "REPLACE")
            cleaned_verts += 1

        if pal_list is not None:
            pal_set = set(pal_list)
            for vg in list(obj.vertex_groups):
                if vg.name not in pal_set:
                    obj.vertex_groups.remove(vg)
                    removed_groups += 1
    return {"vertices_cleaned": cleaned_verts, "groups_removed": removed_groups}


def transfer_weights(
    targets: Iterable,
    donor,
    *,
    max_influences: int = 6,
    palette: list[str] | None = None,
    armature=None,
    package: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """Transfer bone weights from `donor` onto each target mesh via DATA_TRANSFER, then limit & normalize."""

    if donor is None:
        raise ValueError(tr("No donor mesh or reference body found in the scene."))
    _ensure_object_mode()
    target_list = [o for o in targets if getattr(o, "type", "") == "MESH" and o is not donor]
    if not target_list:
        raise ValueError(tr("Select a mesh to transfer weights onto."))

    from .blender_io import _rest_pose

    # A test pose would move the source away from a mesh that is not on the rig yet.
    with _kept_selection(), _rest_pose([donor, *target_list]):
        for obj in target_list:
            mod = obj.modifiers.new(name="CDMW_WeightTransfer", type="DATA_TRANSFER")
            mod.object = donor
            mod.use_vert_data = True
            mod.data_types_verts = {"VGROUP_WEIGHTS"}
            mod.vert_mapping = "POLYINTERP_NEAREST"
            for other in bpy.context.view_layer.objects:
                other.select_set(other is obj)
            bpy.context.view_layer.objects.active = obj
            try:
                bpy.ops.object.datalayout_transfer(modifier=mod.name)
                bpy.ops.object.modifier_apply(modifier=mod.name)
            except Exception:
                if mod.name in obj.modifiers:
                    obj.modifiers.remove(mod)
                raise

    return clean_and_limit_weights(
        target_list,
        package=package,
        max_influences=max_influences,
        palette=palette,
        armature=armature,
    )


def auto_bind_to_rig(
    targets: Iterable,
    armature,
    *,
    donor=None,
    max_influences: int = 6,
    palette: list[str] | None = None,
    package: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """Parent target meshes cleanly to `armature`, attach Armature modifier, and transfer/clean weights."""

    if armature is None:
        raise ValueError(tr("No Crimson Desert Armature found in the scene. Pull or import a Reference Rig first."))
    _ensure_object_mode()
    target_list = [o for o in targets if getattr(o, "type", "") == "MESH"]
    if not target_list:
        raise ValueError(tr("Select at least one mesh object first."))

    for obj in target_list:
        world = obj.matrix_world.copy()
        obj.parent = armature
        obj.matrix_world = world
        arm_mod = next((m for m in obj.modifiers if m.type == "ARMATURE"), None)
        if arm_mod is None:
            arm_mod = obj.modifiers.new(name="Armature", type="ARMATURE")
        arm_mod.object = armature
        arm_mod.use_vertex_groups = True

    if donor is not None and donor not in target_list:
        return transfer_weights(
            target_list,
            donor,
            package=package,
            max_influences=max_influences,
            palette=palette,
            armature=armature,
        )

    need_auto = [o for o in target_list if len(o.vertex_groups) == 0]
    if need_auto:
        for other in bpy.context.view_layer.objects:
            other.select_set(other in need_auto or other is armature)
        bpy.context.view_layer.objects.active = armature
        try:
            bpy.ops.object.parent_set(type="ARMATURE_AUTO")
        except Exception:  # noqa: BLE001 - manual clean pass still runs below
            pass
    return clean_and_limit_weights(
        target_list,
        package=package,
        max_influences=max_influences,
        palette=palette,
        armature=armature,
    )


_SUFFIX_PAIRS = (
    (".L", ".R"),
    (".R", ".L"),
    ("_L", "_R"),
    ("_R", "_L"),
    (" L", " R"),
    (" R", " L"),
)
_INFIX_PAIRS = (
    (" L ", " R "),
    (" R ", " L "),
    ("_L_", "_R_"),
    ("_R_", "_L_"),
    (".L.", ".R."),
    (".R.", ".L."),
)


def _bone_side(name: str) -> str:
    for suffix, side in ((".L", "L"), ("_L", "L"), (" L", "L"), (".R", "R"), ("_R", "R"), (" R", "R")):
        if name.endswith(suffix):
            return side
    for infix, side in ((" L ", "L"), ("_L_", "L"), (".L.", "L"), (" R ", "R"), ("_R_", "R"), (".R.", "R")):
        if infix in name:
            return side
    return ""


def _pair_bone_name(name: str) -> str | None:
    for src, dst in _SUFFIX_PAIRS:
        if name.endswith(src):
            return name[: -len(src)] + dst
    for src, dst in _INFIX_PAIRS:
        if src in name:
            return name.replace(src, dst, 1)
    return None


def mirror_weights(meshes: Iterable, *, direction: str = "L_TO_R") -> dict[str, int]:
    """Mirror L <-> R vertex weights across local X=0."""

    mirrored = 0
    src_is_left = direction == "L_TO_R"
    src_side = "L" if src_is_left else "R"
    for obj in meshes:
        if getattr(obj, "type", "") != "MESH" or obj.data is None:
            continue
        verts = obj.data.vertices
        if not verts:
            continue
        tree = kdtree.KDTree(len(verts))
        for idx, vert in enumerate(verts):
            tree.insert(vert.co, idx)
        tree.balance()

        idx_to_name = {vg.index: vg.name for vg in obj.vertex_groups}
        pair_map: dict[str, str] = {}
        for name in list(idx_to_name.values()):
            mate = _pair_bone_name(name)
            if mate is None:
                continue
            if _bone_side(name) == src_side:
                if obj.vertex_groups.get(mate) is None:
                    vg_new = obj.vertex_groups.new(name=mate)
                    idx_to_name[vg_new.index] = vg_new.name
                pair_map[name] = mate

        for vert in verts:
            if (vert.co.x < 0.0) if src_is_left else (vert.co.x > 0.0):
                # Read from source side at mirrored X coordinate.
                _co, src_idx, _dist = tree.find(Vector((-vert.co.x, vert.co.y, vert.co.z)))
                if src_idx is None:
                    continue
                src_vert = verts[src_idx]
                src_weights = [
                    (idx_to_name.get(elem.group, ""), float(elem.weight))
                    for elem in src_vert.groups
                ]
                old_groups = [idx_to_name.get(elem.group, "") for elem in vert.groups]
                for old_name in old_groups:
                    if old_name:
                        vg_old = obj.vertex_groups.get(old_name)
                        if vg_old is not None:
                            vg_old.remove([vert.index])
                for gname, weight in src_weights:
                    if not gname:
                        continue
                    dst_name = pair_map.get(gname, gname if _pair_bone_name(gname) is None else "")
                    if dst_name:
                        vg = obj.vertex_groups.get(dst_name)
                        if vg is None:
                            vg = obj.vertex_groups.new(name=dst_name)
                            idx_to_name[vg.index] = vg.name
                        vg.add([vert.index], weight, "REPLACE")
                mirrored += 1
    return {"vertices_mirrored": mirrored}


__all__ = [
    "auto_bind_to_rig",
    "can_give_weights",
    "clean_and_limit_weights",
    "find_donor_mesh",
    "find_target_armature",
    "max_influences_for_object",
    "influence_caps",
    "vertex_limits",
    "mirror_weights",
    "palette_for_object",
    "selected_meshes",
    "transfer_weights",
    "weight_transfer_pair",
]
