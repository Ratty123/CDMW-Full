"""Blender-side import, export and snapshots for the CDMW Bridge.

Every glTF call uses the pinned options in `core/features.py`; feature
detection runs first and refuses a Blender that lacks one.
"""

from __future__ import annotations

import math
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Mapping

import bpy

from .core import checks, features, glb_verify

ID_ATTRIBUTE = glb_verify.VERTEX_ID_ATTRIBUTE
TAG_KEYS = ("cdmw_link_id", "cdmw_generation", "cdmw_asset_id", "cdmw_part_index", "cdmw_role")
FLIP_NODE_LABEL = "CDMW DirectX to OpenGL normal"
REFERENCE_COLLECTION = "CDMW Reference"
RIG_COLLECTION = "CDMW Rig"
ROOT_COLLECTION = "CDMW"


# -- feature detection -----------------------------------------------------------

def _operator_properties(operator) -> dict[str, dict[str, Any]]:
    rows = {}
    for prop in operator.get_rna_type().properties:
        if prop.identifier == "rna_type":
            continue
        row: dict[str, Any] = {"type": prop.type}
        if prop.type == "ENUM":
            row["enum"] = [item.identifier for item in prop.enum_items]
        rows[prop.identifier] = row
    return rows


def option_report() -> dict[str, Any]:
    imports = _operator_properties(bpy.ops.import_scene.gltf)
    exports = _operator_properties(bpy.ops.export_scene.gltf)
    return {
        "import": imports, "export": exports,
        "missing": [f"import.{n}" for n in features.missing_options(features.PINNED_IMPORT, imports)]
        + [f"export.{n}" for n in features.missing_options(features.PINNED_EXPORT, exports)],
    }


def require_features() -> None:
    report = option_report()
    if report["missing"]:
        raise features.FeatureError(report["missing"])


def blender_version() -> tuple[int, int, int]:
    return tuple(bpy.app.version[:3])


# -- import -----------------------------------------------------------------------

def _collection(name: str, parent=None):
    collection = bpy.data.collections.get(name)
    if collection is None:
        collection = bpy.data.collections.new(name)
    target_parent = parent or bpy.context.scene.collection
    if collection.name not in target_parent.children:
        target_parent.children.link(collection)
    return collection


def _move_to(objects: Iterable, collection) -> None:
    for obj in objects:
        for owner in list(obj.users_collection):
            owner.objects.unlink(obj)
        collection.objects.link(obj)


def import_glb(path: Path | str) -> list:
    """Import with the pinned options, then shade smooth keeping custom normals (`P2`)."""

    require_features()
    before = set(bpy.data.objects)
    collections_before = set(bpy.data.collections)
    result = bpy.ops.import_scene.gltf(filepath=str(path), **features.PINNED_IMPORT)
    if "FINISHED" not in result:
        raise RuntimeError(f"Blender's glTF importer refused {Path(path).name}.")
    created = [obj for obj in bpy.data.objects if obj not in before]
    for obj in created:
        if obj.type == "MESH":
            mesh = obj.data
            mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
            mesh.update()
    # `import_scene_as_collection` makes a collection per file; the bridge files objects itself.
    for collection in [c for c in bpy.data.collections if c not in collections_before]:
        if not collection.objects and not collection.children:
            bpy.data.collections.remove(collection)
    return created


def _part_rows(package: Mapping[str, Any], asset_id: str) -> list[Mapping[str, Any]]:
    return [row for row in package.get("parts", ()) if str(row.get("asset_id")) == asset_id]


def tag_objects(created: Iterable, package: Mapping[str, Any], asset: Mapping[str, Any], *, link_id: str,
                generation: int, role: str = "edit") -> list:
    """Tag imported Part objects from the node extras CDMW wrote, never from names (`P9`)."""

    rows = {int(row["part_index"]): row for row in _part_rows(package, str(asset["asset_id"]))}
    tagged = []
    for obj in created:
        if obj.type != "MESH":
            continue
        source = obj if "cdmw_part_index" in obj.keys() else obj.data
        if "cdmw_part_index" not in source.keys() or str(source.get("cdmw_asset_id")) != str(asset["asset_id"]):
            continue
        index = int(source["cdmw_part_index"])
        obj["cdmw_part_index"] = index
        row = rows.get(index)
        if row is None:
            continue
        obj["cdmw_link_id"] = link_id
        obj["cdmw_generation"] = int(generation)
        obj["cdmw_asset_id"] = str(asset["asset_id"])
        obj["cdmw_role"] = role
        obj["cdmw_node_name"] = str(row.get("node", row.get("mesh", obj.name)))
        obj["cdmw_mesh_name"] = str(row.get("mesh", obj.data.name))
        obj["cdmw_matrix"] = [v for column in obj.matrix_world for v in column]
        tagged.append(obj)
    return tagged


def load_asset(glb_path: Path | str, package: Mapping[str, Any], asset: Mapping[str, Any], *, link_id: str,
               generation: int) -> list:
    """Import one package GLB; each worn-set piece gets its own `CDMW/<piece>` collection."""

    created = import_glb(glb_path)
    root = _collection(ROOT_COLLECTION)
    target = _collection(f"{ROOT_COLLECTION}/{asset.get('stem') or asset['asset_id']}", root)
    _move_to(created, target)
    tagged = tag_objects(created, package, asset, link_id=link_id, generation=generation)
    rows = {int(r["part_index"]): r for r in _part_rows(package, str(asset["asset_id"]))}
    pieces = {str(r.get("piece_stem") or "") for r in rows.values()}
    for obj in tagged:
        row = rows.get(int(obj["cdmw_part_index"]), {})
        obj["cdmw_piece"] = str(row.get("piece") or asset["asset_id"])
        if len(pieces) > 1:
            _move_to([obj], _collection(f"{ROOT_COLLECTION}/{row.get('piece_stem') or obj['cdmw_piece']}", root))
        wire_pbr_material(obj, rows.values())
    from . import textures

    textures.mark_sources(tagged)
    return tagged


def load_rig(glb_path: Path | str) -> list:
    """A pulled rig: its armature is selectable (`CDMW Rig`), its body a non-selectable reference."""

    created = import_glb(glb_path)
    armatures = [obj for obj in created if obj.type == "ARMATURE"]
    rig = _collection(RIG_COLLECTION)
    _move_to(armatures, rig)
    reference = _collection(REFERENCE_COLLECTION)
    others = [obj for obj in created if obj.type != "ARMATURE"]
    _move_to(others, reference)
    reference.hide_select = True
    for obj in others:
        obj["cdmw_reference"] = True
        obj.hide_select = True
    for obj in armatures:
        obj["cdmw_rig"] = True
    return created


def load_reference(glb_path: Path | str) -> list:
    """Import a reference body into a non-selectable collection it never leaves."""

    created = import_glb(glb_path)
    reference = _collection(REFERENCE_COLLECTION)
    _move_to(created, reference)
    reference.hide_select = True
    for obj in created:
        obj["cdmw_reference"] = True
        obj.hide_select = True
    return created


# -- in-place update (`P5`) ---------------------------------------------------------

def swap_mesh_data(target, incoming) -> None:
    """Move `incoming`'s mesh datablock onto the tagged `target`, keeping its object.

    The object keeps its name, custom properties, modifiers, parenting and
    Armature target. Vertex group names live on the mesh datablock, so they
    arrive with it; clearing the object's groups would wipe the weights.
    """

    old = target.data
    target.data = incoming.data
    if old.users == 0:
        bpy.data.meshes.remove(old)


def _part_key(obj) -> tuple[str, int] | None:
    source = obj if "cdmw_part_index" in obj.keys() else getattr(obj, "data", None)
    if obj.type != "MESH" or source is None or "cdmw_part_index" not in source.keys():
        return None
    return str(source.get("cdmw_asset_id", "")), int(source["cdmw_part_index"])


def update_in_place(tagged: list, created: list) -> list:
    """Swap freshly imported Parts onto the existing tagged objects; discard the rest."""

    by_index = {(str(o["cdmw_asset_id"]), int(o["cdmw_part_index"])): o for o in tagged}
    updated = []
    for obj in created:
        key = _part_key(obj)
        if key is not None:
            target = by_index.get(key)
            if target is not None:
                swap_mesh_data(target, obj)
                updated.append(target)
    for obj in created:
        if obj.name in bpy.data.objects and obj not in updated:
            data = obj.data if obj.type == "MESH" else None
            bpy.data.objects.remove(obj, do_unlink=True)
            if data is not None and data.users == 0:
                bpy.data.meshes.remove(data)
    return updated


# -- PBR wiring with the DirectX -> OpenGL normal flip ------------------------------

def wire_pbr_material(obj, part_rows: Iterable[Mapping[str, Any]]) -> int:
    """Insert a green-channel flip before each Normal Map node fed by a DirectX map.

    The glTF importer already wires Base Color, Metallic/Roughness, Emission
    and Alpha. Crimson Desert normal maps are DirectX (green down); Blender
    expects OpenGL, so the flip lives in the node graph and the image stays
    byte-identical for texture sync (`core/textures.py` flips the PNG back).
    """

    rows = {int(r["part_index"]): r for r in part_rows}
    row = rows.get(int(obj.get("cdmw_part_index", -1)), {})
    if str(row.get("normal_space", "directx")) != "directx":
        return 0
    flipped = 0
    for slot in obj.material_slots:
        material = slot.material
        if material is None or not material.use_nodes:
            continue
        tree = material.node_tree
        for node in list(tree.nodes):
            if node.type != "NORMAL_MAP":
                continue
            color = node.inputs["Color"]
            if not color.is_linked:
                continue
            source = color.links[0].from_socket
            if getattr(source.node, "label", "") == FLIP_NODE_LABEL:
                continue
            flipped += _insert_green_flip(tree, source, color)
    return flipped


def _insert_green_flip(tree, source, target) -> int:
    separate = tree.nodes.new("ShaderNodeSeparateColor")
    invert = tree.nodes.new("ShaderNodeMath")
    combine = tree.nodes.new("ShaderNodeCombineColor")
    invert.operation = "SUBTRACT"
    invert.inputs[0].default_value = 1.0
    for node in (separate, invert, combine):
        node.label = FLIP_NODE_LABEL
        node.location = (target.node.location.x - 220, target.node.location.y)
    for link in list(target.links):
        tree.links.remove(link)
    tree.links.new(source, separate.inputs[0])
    tree.links.new(separate.outputs[0], combine.inputs[0])
    tree.links.new(separate.outputs[1], invert.inputs[1])
    tree.links.new(invert.outputs[0], combine.inputs[1])
    tree.links.new(separate.outputs[2], combine.inputs[2])
    tree.links.new(combine.outputs[0], target)
    return 1


# -- export -------------------------------------------------------------------------

@contextmanager
def object_mode():
    """Read mesh data in Object Mode, then give the artist their mode and active object back.

    Edit Mode keeps its changes in a BMesh; mesh data (UV loops above all)
    is stale or empty until the mode is left.
    """

    mode = bpy.context.mode
    active = bpy.context.view_layer.objects.active
    switched = mode != "OBJECT" and bpy.ops.object.mode_set.poll()
    if switched:
        bpy.ops.object.mode_set(mode="OBJECT")
    try:
        yield
    finally:
        if switched and mode == "EDIT_MESH" and active is not None and active.name in bpy.context.view_layer.objects:
            bpy.context.view_layer.objects.active = active
            bpy.ops.object.mode_set(mode="EDIT")


@contextmanager
def _rest_pose(objects: Iterable):
    armatures = {obj.find_armature() for obj in objects if obj.type == "MESH"} - {None}
    saved = {arm: arm.data.pose_position for arm in armatures}
    for arm in armatures:
        arm.data.pose_position = "REST"
    try:
        yield armatures
    finally:
        for arm, value in saved.items():
            arm.data.pose_position = value


@contextmanager
def _source_names(objects: Iterable):
    """Give each Part its source node and mesh names for the export, then restore them."""

    renames = []

    def claim(collection, item, wanted):
        holder = collection.get(wanted)
        if holder is not None and holder != item:
            renames.append((holder, holder.name))
            holder.name = f"{wanted}__cdmw_hold"
        renames.append((item, item.name))
        item.name = wanted

    try:
        for obj in objects:
            claim(bpy.data.objects, obj, str(obj["cdmw_node_name"]))
            claim(bpy.data.meshes, obj.data, str(obj["cdmw_mesh_name"]))
        yield
    finally:
        for item, name in reversed(renames):
            item.name = name


@contextmanager
def _selection(objects: Iterable):
    view_layer = bpy.context.view_layer
    previous = [obj for obj in view_layer.objects if obj.select_get()]
    active = view_layer.objects.active
    mode = bpy.context.mode
    if mode != "OBJECT" and bpy.ops.object.mode_set.poll():
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in previous:
        obj.select_set(False)
    hidden = []
    for obj in objects:
        if obj.hide_get():
            hidden.append(obj)
            obj.hide_set(False)
        obj.select_set(True)
    try:
        yield
    finally:
        for obj in view_layer.objects:
            obj.select_set(False)
        for obj in previous:
            if obj.name in view_layer.objects:
                obj.select_set(True)
        for obj in hidden:
            obj.hide_set(True)
        view_layer.objects.active = active
        if mode == "EDIT_MESH" and active is not None and bpy.ops.object.mode_set.poll():
            bpy.ops.object.mode_set(mode="EDIT")


def export_parts(parts: list, path: Path | str) -> dict[str, Any]:
    """Export tagged Parts (and their armature) at Rest Pose, then verify the GLB (`B6`)."""

    require_features()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    armatures = {obj.find_armature() for obj in parts} - {None}
    selected = [*parts, *armatures]
    with _rest_pose(parts), _source_names(parts), _selection(selected):
        result = bpy.ops.export_scene.gltf(filepath=str(path), **features.PINNED_EXPORT)
    if "FINISHED" not in result:
        raise RuntimeError("Blender's glTF exporter did not finish.")
    expected = [{"mesh": str(obj["cdmw_mesh_name"])} for obj in parts]
    return glb_verify.verify_glb_file(path, expected_parts=expected)


def user_models(link_id: str) -> list:
    """Meshes the artist made: selected ones first, never a CDMW Part or reference."""

    candidates = [obj for obj in bpy.data.objects if obj.type == "MESH" and "cdmw_part_index" not in obj.keys()
                  and not obj.get("cdmw_reference") and obj.name in bpy.context.view_layer.objects]
    selected = [obj for obj in candidates if obj.select_get()]
    return selected or candidates


def export_objects(objects: list, path: Path | str) -> dict[str, Any]:
    """Export the artist's own models (and their armature) at Rest Pose, then verify the GLB."""

    require_features()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    armatures = {obj.find_armature() for obj in objects} - {None}
    with _rest_pose(objects), _selection([*objects, *armatures]):
        result = bpy.ops.export_scene.gltf(filepath=str(path), **features.PINNED_EXPORT)
    if "FINISHED" not in result:
        raise RuntimeError("Blender's glTF exporter did not finish.")
    return glb_verify.verify_glb_file(path)


def run_new_item_checks(objects: list, rig_bones: Iterable[str]) -> dict[str, Any]:
    """Weight and palette diagnostics for Send to Create New Item (no CDMW vertex ids)."""

    palette = list(rig_bones)
    findings = []
    with object_mode():
        snaps = [(obj, snapshot(obj)) for obj in objects]
    for obj, snap in snaps:
        snap["vertex_ids"] = [0.0] * len(snap["positions"])
        expected = {"name": obj.name, "vertex_count": -1, "skinned": obj.find_armature() is not None,
                    "palette": palette, "max_influences": checks.ORDINARY_MAX_INFLUENCES}
        findings.extend(f for f in checks.check_part(snap, expected)
                        if f.code not in {"ID_INVALID", "TOPOLOGY_CHANGED", "UV_SEAM_ADDED", "HARD_EDGE",
                                          "LOOSE_VERTICES", "ID_MISSING"})
    return checks.summarize(findings, "new_item")


# -- snapshots for the checks ---------------------------------------------------------

def deform_bone_names(obj) -> set[str]:
    armature = obj.find_armature()
    if armature is None:
        return set()
    return {bone.name for bone in armature.data.bones if bone.use_deform}


def snapshot(obj) -> dict[str, Any]:
    """Plain facts about one Part for `core.checks.check_part`."""

    mesh = obj.data
    count = len(mesh.vertices)
    positions = [tuple(v.co) for v in mesh.vertices]
    faces = [list(p.vertices) for p in mesh.polygons]
    ids = None
    attribute = mesh.attributes.get(ID_ATTRIBUTE)
    if attribute is not None and attribute.domain == "POINT" and attribute.data_type in {"FLOAT", "INT"}:
        ids = [float(d.value) for d in attribute.data]
    try:
        corner_normals = [tuple(n.vector) for n in mesh.corner_normals]
    except AttributeError:  # Blender 4.0 and older
        mesh.calc_normals_split()
        corner_normals = [tuple(loop.normal) for loop in mesh.loops]
    corner_uvs = []
    if mesh.uv_layers:
        layer = mesh.uv_layers[0]
        corner_uvs = [tuple(layer.data[i].uv) for i in range(len(mesh.loops))]
    deform = deform_bone_names(obj)
    names = {group.index: group.name for group in obj.vertex_groups}
    weights = []
    for vertex in mesh.vertices:
        row = []
        for group in vertex.groups:
            name = names.get(group.group)
            if name is not None and (not deform or name in deform) and group.weight > 0.0:
                row.append((name, float(group.weight)))
        weights.append(row)
    modifiers = [{"type": m.type, "name": m.name, "enabled": bool(m.show_viewport or m.show_render)}
                 for m in obj.modifiers if m.type != "ARMATURE"]
    baseline = list(obj.get("cdmw_matrix", []))
    current = [v for column in obj.matrix_world for v in column]
    transform_changed = bool(baseline) and any(abs(a - b) > 1e-5 for a, b in zip(baseline, current))
    shape_keys = []
    if mesh.shape_keys:
        shape_keys = [{"name": k.name, "value": float(k.value)} for k in mesh.shape_keys.key_blocks[1:]]
    unreturned = [layer.name for layer in mesh.uv_layers[2:]]
    return {
        "object": obj.name, "asset_id": str(obj.get("cdmw_asset_id", "")),
        "part_index": int(obj.get("cdmw_part_index", -1)), "positions": positions, "faces": faces,
        "vertex_ids": ids, "corner_normals": corner_normals, "corner_uvs": corner_uvs, "weights": weights,
        "modifiers": modifiers, "transform_changed": transform_changed, "shape_keys": shape_keys,
        "unreturned": unreturned, "vertex_count": count,
    }


def tagged_parts(link_id: str | None = None) -> list:
    rows = []
    for obj in bpy.data.objects:
        if obj.type == "MESH" and "cdmw_part_index" in obj.keys() and not obj.get("cdmw_reference"):
            if link_id is None or obj.get("cdmw_link_id") == link_id:
                rows.append(obj)
    return rows


def extra_objects(link_id: str) -> list[str]:
    """Untagged meshes inside the link's CDMW collections."""

    names = []
    root = bpy.data.collections.get(ROOT_COLLECTION)
    if root is None:
        return names
    for collection in [root, *root.children_recursive]:
        for obj in collection.objects:
            if obj.type == "MESH" and "cdmw_part_index" not in obj.keys() and not obj.get("cdmw_reference"):
                names.append(obj.name)
    return sorted(set(names))


def run_checks(parts: list, package: Mapping[str, Any], route: str, *, link_id: str,
               dirty_assets: Iterable[str] | None = None) -> dict[str, Any]:
    package_parts = list(package.get("parts", ()))
    if route != "edit":
        # Identity rules judge only same-topology edits; replacement keeps the weight and modifier rules.
        package_parts = [{**row, "vertex_count": -1, "topology": None, "max_influences":
                          checks.ORDINARY_MAX_INFLUENCES if route == "replacement" else row.get("max_influences")}
                         for row in package_parts]
    with object_mode():
        snapshots = [snapshot(obj) for obj in parts]
    if route != "edit":
        for snap in snapshots:
            snap["vertex_ids"] = [0.0] * len(snap["positions"]) if snap["vertex_ids"] is None else snap["vertex_ids"]
    findings = checks.check_scene(snapshots, package_parts, extra_objects=extra_objects(link_id),
                                  dirty_only=dirty_assets)
    if route != "edit":
        findings = [f for f in findings if f.code not in {"ID_MISSING", "ID_INVALID", "TOPOLOGY_CHANGED",
                                                          "UV_SEAM_ADDED", "HARD_EDGE", "LOOSE_VERTICES"}]
    return checks.summarize(findings, route)


def finite(value: float) -> bool:
    return math.isfinite(value)


__all__ = [
    "FLIP_NODE_LABEL", "REFERENCE_COLLECTION", "ROOT_COLLECTION", "TAG_KEYS", "blender_version", "export_parts",
    "extra_objects", "import_glb", "load_asset", "load_reference", "option_report", "require_features",
    "run_checks", "snapshot", "swap_mesh_data", "tag_objects", "tagged_parts", "update_in_place",
    "wire_pbr_material",
]
