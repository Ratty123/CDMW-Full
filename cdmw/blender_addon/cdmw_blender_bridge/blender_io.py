"""Blender-side import, export and snapshots for the CDMW Bridge.

Every glTF call uses the pinned options in `core/features.py`; feature
detection runs first and refuses a Blender that lacks one.
"""

from __future__ import annotations

import json
import math
import re
from array import array
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Mapping

import bpy

from . import bone_shapes
from .core import checks, features, glb_verify, protocol
from .core.names import slot_name
from .i18n import tr

ID_ATTRIBUTE = glb_verify.VERTEX_ID_ATTRIBUTE
TAG_KEYS = ("cdmw_link_id", "cdmw_generation", "cdmw_asset_id", "cdmw_part_index", "cdmw_role")
FLIP_NODE_LABEL = "CDMW DirectX to OpenGL normal"
REFERENCE_COLLECTION = "CDMW Reference"
RIG_COLLECTION = "CDMW Rig"
ROOT_COLLECTION = "CDMW"
#: On an artist's own mesh: the asset id of the piece it was added to.
ADDED_TO = "cdmw_added_to"
#: On an imported mesh: the shape keys that were on when it came, and how far.
SHAPE_VALUES_KEY = "cdmw_shape_values"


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


def _restore_pac_bind_positions(mesh, positions) -> None:
    """Undo glTF import's bind-pose reskinning, before the first user edit."""
    attribute = mesh.attributes.get(ID_ATTRIBUTE)
    if (attribute is None or attribute.domain != "POINT" or attribute.data_type not in {"FLOAT", "INT"}
            or len(attribute.data) != len(mesh.vertices) or mesh.shape_keys):
        raise RuntimeError(f"Cannot restore PAC rest positions for {mesh.name}.")
    # Blender may reorder vertices. Use its glTF Y-up to Z-up conversion and
    # scene unit scale, looking up each original position by the stable ID.
    scale = 1.0 / bpy.context.scene.unit_settings.scale_length
    coords = array("f")
    for row in attribute.data:
        index = int(row.value)
        if index != row.value or not 0 <= index < len(positions):
            raise RuntimeError(f"Cannot restore PAC rest positions for {mesh.name}.")
        x, y, z = positions[index]
        coords.extend((x * scale, -z * scale, y * scale))
    mesh.vertices.foreach_set("co", coords)
    del mesh["cdmw_pac_bind_positions"]


def _shade_smooth(mesh) -> None:
    """Shade every face smooth without changing the normals the file holds.

    Blender stores custom normals against the shading of each face, so a face
    that arrives flat would turn its normals when it becomes smooth.
    """
    kept = [tuple(row.vector) for row in mesh.corner_normals] if mesh.has_custom_normals else None
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    if kept:
        mesh.normals_split_custom_set(kept)
    mesh.update()


def import_glb(path: Path | str) -> list:
    """Import with the pinned options, then shade smooth keeping custom normals (`P2`)."""

    require_features()
    before = set(bpy.data.objects)
    collections_before = set(bpy.data.collections)
    result = bpy.ops.import_scene.gltf(filepath=str(path), **features.PINNED_IMPORT)
    if "FINISHED" not in result:
        raise RuntimeError(f"Blender's glTF importer refused {Path(path).name}.")
    created = [obj for obj in bpy.data.objects if obj not in before]
    positions = None
    for obj in created:
        if obj.type == "MESH":
            mesh = obj.data
            if mesh.get("cdmw_pac_bind_positions"):
                if positions is None:
                    positions = glb_verify.pac_bind_positions(Path(path).read_bytes())
                _restore_pac_bind_positions(mesh, positions[int(mesh["cdmw_part_index"])])
            _shade_smooth(mesh)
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
        source_path = str(row.get("piece_source_path") or package.get("source_path") or "").strip()
        if source_path:
            obj["cdmw_source_path"] = source_path
        obj["cdmw_matrix"] = [v for column in obj.matrix_world for v in column]
        keys = obj.data.shape_keys.key_blocks[1:] if getattr(obj.data, "shape_keys", None) else ()
        on = {key.name: float(key.value) for key in keys if abs(key.value) > 1e-6}
        if on:
            obj.data[SHAPE_VALUES_KEY] = on
        tagged.append(obj)
    return tagged


def _draw_rig(armature, mode: str) -> None:
    """Draw the bones of `armature` connected, as sticks or as octahedrons."""

    data = getattr(armature, "data", None)
    if data is not None and hasattr(data, "display_type"):
        data.display_type = "OCTAHEDRAL" if mode == "octahedral" else "STICK"
    if mode in {"stick", "octahedral"}:
        bone_shapes.clear(armature)
    else:
        bone_shapes.connect(armature)


def configure_imported_armatures(objects: Iterable, rig_display: str = protocol.DEFAULT_RIG_DISPLAY) -> int:
    """Draw imported armatures the chosen way. A hidden one is connected when it is shown again."""

    mode = protocol.rig_display_mode(rig_display)
    count = 0
    for obj in objects:
        if getattr(obj, "type", "") != "ARMATURE":
            continue
        _draw_rig(obj, mode)
        if mode == "hidden":
            try:
                obj.hide_set(True)
            except Exception:  # noqa: BLE001
                pass
        count += 1
    return count


def set_viewport_shading(mode: str = "MATERIAL") -> bool:
    """Switch Solid 3D viewports across all screens to `mode` (e.g. `MATERIAL`)."""

    if getattr(bpy.app, "background", False):
        return False
    changed = False
    try:
        screens = []
        seen_screens: set[int] = set()

        def _add_screen(screen) -> None:
            if screen is not None and id(screen) not in seen_screens:
                seen_screens.add(id(screen))
                screens.append(screen)

        for screen in getattr(bpy.data, "screens", ()) or ():
            _add_screen(screen)
        for wm in getattr(bpy.data, "window_managers", ()) or ():
            for window in getattr(wm, "windows", ()) or ():
                _add_screen(getattr(window, "screen", None))
        ctx_wm = getattr(bpy.context, "window_manager", None)
        for window in getattr(ctx_wm, "windows", ()) or ():
            _add_screen(getattr(window, "screen", None))

        for screen in screens:
            for area in getattr(screen, "areas", ()) or ():
                if getattr(area, "type", "") != "VIEW_3D":
                    continue
                for space in getattr(area, "spaces", ()) or ():
                    if getattr(space, "type", "") != "VIEW_3D":
                        continue
                    shading = getattr(space, "shading", None)
                    if shading is not None and getattr(shading, "type", "") == "SOLID":
                        shading.type = str(mode)
                        changed = True
    except Exception:  # noqa: BLE001
        return changed
    return changed


def toggle_rig_visibility(armature) -> bool:
    """Toggle viewport visibility on `armature`; returns True if now hidden."""

    if armature is None or getattr(armature, "type", "") != "ARMATURE":
        return False
    hidden = bool(armature.hide_get())
    armature.hide_set(not hidden)
    return not hidden


def set_rig_display_type(armature, display_type: str) -> str:
    """Draw `armature` as `CONNECTED`, `STICK` or `OCTAHEDRAL` and unhide it."""

    if armature is None or getattr(armature, "type", "") != "ARMATURE":
        return ""
    value = str(display_type).upper()
    if value not in {"CONNECTED", "OCTAHEDRAL"}:
        value = "STICK"
    _draw_rig(armature, value.lower())
    try:
        armature.hide_set(False)
    except Exception:  # noqa: BLE001
        pass
    return value


_PIECE_SLOT_HINTS = (
    (("_ub_acc_", "_ubacc_"), "Upper Acc"),
    (("_ub_",), "Upper"),
    (("_lb_",), "Lower"),
    (("_cloak_",), "Cloak"),
    (("_hel_", "_helmet_", "_head_"), "Head"),
    (("_hand_", "_gloves_", "_glove_"), "Hands"),
    (("_shoes_", "_boots_", "_boot_", "_foot_"), "Feet"),
    (("_sho_", "_shoulder_"), "Shoulders"),
    (("_hair_",), "Hair"),
    (("_shield_",), "Shield"),
    (("_l_",), "L"),
    (("_r_",), "R"),
)


def _piece_slot_hint(stem: str) -> str:
    clean = str(stem or "").strip()
    if not clean:
        return ""
    padded = f"_{clean.casefold()}_"
    for tokens, label in _PIECE_SLOT_HINTS:
        if any(tok in padded for tok in tokens):
            return label
    return clean


def _collection_name(prefix: str, label: str, fallback: str) -> str:
    clean = str(label or fallback or "mesh").strip() or "mesh"
    return _truncate_id_name(f"{prefix}/{clean}")


def _asset_collection(prefix: str, label: str, asset: Mapping[str, Any], parent):
    """The collection of one asset. One item can bring several models, and each needs its own."""

    asset_id = str(asset["asset_id"])
    stem = str(asset.get("stem") or asset_id)
    name = ""
    for detail in ("", slot_name(stem, tr), stem, asset_id):
        name = _collection_name(prefix, f"{label} · {detail}" if detail else label, asset_id)
        there = bpy.data.collections.get(name)
        if there is None or not any(str(obj.get("cdmw_asset_id") or asset_id) != asset_id for obj in there.objects):
            break
    return _collection(name, parent)


def _piece_collection_labels(rows: Iterable[Mapping[str, Any]], fallback_asset_id: str) -> dict[str, str]:
    by_piece: dict[str, tuple[str, str]] = {}
    for row in rows:
        piece_key = str(row.get("piece") or fallback_asset_id)
        if piece_key in by_piece:
            continue
        stem = str(row.get("piece_stem") or piece_key)
        disp = str(row.get("piece_display_name") or "").strip()
        by_piece[piece_key] = (stem, disp)

    counts: dict[str, int] = {}
    for _stem, disp in by_piece.values():
        if disp:
            k = disp.casefold()
            counts[k] = counts.get(k, 0) + 1

    prelim: dict[str, str] = {}
    for piece_key, (stem, disp) in by_piece.items():
        if not disp:
            prelim[piece_key] = stem
        elif counts.get(disp.casefold(), 0) <= 1:
            prelim[piece_key] = disp
        else:
            hint = _piece_slot_hint(stem)
            prelim[piece_key] = f"{disp} · {hint}" if hint else f"{disp} · {stem}"

    prelim_counts: dict[str, int] = {}
    for label in prelim.values():
        k = label.casefold()
        prelim_counts[k] = prelim_counts.get(k, 0) + 1

    resolved: dict[str, str] = {}
    for piece_key, label in prelim.items():
        stem, disp = by_piece[piece_key]
        if disp and prelim_counts.get(label.casefold(), 0) > 1 and stem and stem not in label:
            resolved[piece_key] = f"{disp} · {stem}"
        else:
            resolved[piece_key] = label
    return resolved


def _activate_collection(collection) -> None:
    """Best-effort make `collection` the active layer collection so newly added meshes land inside it."""

    try:
        root_lc = bpy.context.view_layer.layer_collection
    except Exception:  # noqa: BLE001
        return
    stack = [root_lc]
    while stack:
        lc = stack.pop()
        if getattr(lc, "collection", None) is collection:
            try:
                bpy.context.view_layer.active_layer_collection = lc
            except Exception:  # noqa: BLE001
                pass
            return
        stack.extend(getattr(lc, "children", ()) or ())


def load_asset(glb_path: Path | str, package: Mapping[str, Any], asset: Mapping[str, Any], *, link_id: str,
               generation: int, root_subcollection: str = "", rig_display: str = protocol.DEFAULT_RIG_DISPLAY,
               image_hashes: dict[int, str] | None = None) -> list:
    """Import one package GLB; each piece gets its own collection under `CDMW/`."""

    created = import_glb(glb_path)
    root = _collection(ROOT_COLLECTION)
    parent_col = _collection(_collection_name(ROOT_COLLECTION, root_subcollection, "Character"), root) if root_subcollection else root
    col_prefix = f"{ROOT_COLLECTION}/{root_subcollection}" if root_subcollection else ROOT_COLLECTION
    asset_label = str(asset.get("display_name") or asset.get("stem") or asset["asset_id"])
    configure_imported_armatures(created, rig_display=rig_display)
    tagged = tag_objects(created, package, asset, link_id=link_id, generation=generation)
    rows = {int(r["part_index"]): r for r in _part_rows(package, str(asset["asset_id"]))}
    pieces = {str(r.get("piece_stem") or "") for r in rows.values()}
    piece_labels = _piece_collection_labels(rows.values(), str(asset["asset_id"]))
    target = None
    if len(pieces) <= 1:
        target = _asset_collection(col_prefix, asset_label, asset, parent_col)
        _move_to(created, target)
    else:
        tagged_set = set(tagged)
        untagged = [o for o in created if o not in tagged_set]
        if untagged:
            target = _collection(_collection_name(col_prefix, asset_label, str(asset["asset_id"])), parent_col)
            _move_to(untagged, target)
    for obj in tagged:
        row = rows.get(int(obj["cdmw_part_index"]), {})
        piece_key = str(row.get("piece") or asset["asset_id"])
        obj["cdmw_piece"] = piece_key
        piece_disp = str(row.get("piece_display_name") or asset.get("display_name") or "").strip()
        if piece_disp:
            obj["cdmw_display_name"] = piece_disp
        if len(pieces) > 1:
            piece_label = piece_labels.get(piece_key) or str(row.get("piece_stem") or piece_key)
            active_col = _collection(_collection_name(col_prefix, piece_label, piece_key), parent_col)
            _move_to([obj], active_col)
        store_material_provenance(obj, row)
        wire_pbr_material(obj, rows.values())
    _activate_collection(target if (len(pieces) <= 1 and target is not None) else parent_col)
    from . import originals, textures

    textures.mark_sources(tagged, hash_cache=image_hashes)
    originals.remember(tagged)
    return created


def fuse_character_armatures(objects: Iterable, character_name: str, *, rig_display: str = protocol.DEFAULT_RIG_DISPLAY):
    """Merge per-piece imported GLB armatures onto one shared character rig."""

    all_objs = list(objects)
    armatures = [obj for obj in all_objs if getattr(obj, "type", "") == "ARMATURE"]
    if not armatures:
        return None
    primary = armatures[0]
    root = _collection(ROOT_COLLECTION)
    char_col = _collection(f"{ROOT_COLLECTION}/{character_name}", root)
    primary.name = f"{character_name}_Rig"
    primary["cdmw_rig"] = True
    _move_to([primary], char_col)
    configure_imported_armatures([primary], rig_display=rig_display)
    secondary = set(armatures[1:])
    for obj in all_objs:
        if getattr(obj, "type", "") != "MESH":
            continue
        if obj.parent in secondary:
            world_mtx = obj.matrix_world.copy()
            obj.parent = primary
            try:
                obj.matrix_world = world_mtx
            except Exception:  # noqa: BLE001
                pass
        for mod in getattr(obj, "modifiers", ()) or ():
            if getattr(mod, "type", "") == "ARMATURE" and getattr(mod, "object", None) in armatures:
                mod.object = primary
    for extra in armatures[1:]:
        try:
            bpy.data.objects.remove(extra, do_unlink=True)
        except Exception:  # noqa: BLE001
            pass
    bone_shapes.sweep()
    return primary


def attach_meshes_to_armature(imported_objects: Iterable, target_armature) -> int:
    """Attach newly imported meshes onto an existing `target_armature` and drop duplicate rigs."""

    if target_armature is None or getattr(target_armature, "type", "") != "ARMATURE":
        return 0
    objs = list(imported_objects)
    imported_arms = [o for o in objs if getattr(o, "type", "") == "ARMATURE" and o is not target_armature]
    attached = 0
    for obj in objs:
        if getattr(obj, "type", "") != "MESH":
            continue
        world = obj.matrix_world.copy()
        obj.parent = target_armature
        try:
            obj.matrix_world = world
        except Exception:  # noqa: BLE001
            pass
        arm_mod = next((m for m in obj.modifiers if m.type == "ARMATURE"), None)
        if arm_mod is None:
            arm_mod = obj.modifiers.new(name="Armature", type="ARMATURE")
        arm_mod.object = target_armature
        arm_mod.use_vertex_groups = True
        attached += 1
    for extra in imported_arms:
        try:
            bpy.data.objects.remove(extra, do_unlink=True)
        except Exception:  # noqa: BLE001
            pass
    bone_shapes.sweep()
    return attached


def load_rig(glb_path: Path | str, *, target: str = "", rig_display: str = protocol.DEFAULT_RIG_DISPLAY) -> list:
    """A pulled rig: its armature is selectable (`CDMW Rig`), its body a non-selectable reference.

    Asking for the same rig again refreshes the body instead of stacking a second one.
    """

    from . import shared_rig

    if target:
        remove_objects([o for o in bpy.data.objects if str(o.get("cdmw_rig_target") or "") == target])
    created = import_glb(glb_path)
    armatures = [obj for obj in created if obj.type == "ARMATURE"]
    others = [obj for obj in created if obj.type != "ARMATURE"]
    configure_imported_armatures(armatures, rig_display=rig_display)
    if shared_rig.join(created, name=shared_rig.rig_name(target)) is None:
        _move_to(armatures, _collection(RIG_COLLECTION))
        for obj in armatures:
            obj["cdmw_rig"] = True
    else:
        armatures = [obj for obj in armatures if is_alive(obj)]
    reference = _collection(REFERENCE_COLLECTION)
    _move_to(others, reference)
    reference.hide_select = True
    for obj in others:
        obj["cdmw_reference"] = True
        obj["cdmw_rig_target"] = target
        obj.hide_select = True
    return [*armatures, *others]


def is_alive(obj) -> bool:
    try:
        return bool(obj.name)
    except ReferenceError:
        return False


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


def tagged_animation_objects(link_id: str | None = None) -> list:
    """What carries the clip of a link: its tagged rig, or the one armature it can only be."""

    objs = [
        obj for obj in bpy.data.objects
        if (obj.get("cdmw_role") == "animation" or obj.get("cdmw_anim_role") == "animation")
        and (link_id is None or obj.get("cdmw_link_id") == link_id)
    ]
    if objs:
        return objs
    armatures = [obj for obj in bpy.data.objects if obj.type == "ARMATURE" and not obj.get("cdmw_reference")]
    active = getattr(getattr(bpy.context.view_layer, "objects", None), "active", None)
    if active in armatures:
        return [active]
    return armatures if len(armatures) == 1 else []


@contextmanager
def _clip_timing(package: Mapping[str, Any]):
    """Run the scene at the game's 30 frames a second before a clip is read.

    Blender's importer turns seconds into frames with the scene's own rate, so a clip that
    came into a 24 fps scene would play, and go back, a fifth too fast.
    """

    scene = bpy.context.scene
    frame_end = package.get("frame_end")
    if not isinstance(frame_end, int) or frame_end < 1:
        yield
        return
    render = getattr(scene, "render", None)
    before = (render.fps, render.fps_base) if render is not None else None
    if render is not None:
        render.fps, render.fps_base = 30, 1.0
    try:
        yield
    except BaseException:
        if before is not None:
            render.fps, render.fps_base = before
        raise
    scene.frame_start = int(package.get("frame_start", 0) or 0)
    scene.frame_end = int(frame_end)


def _action_of(obj):
    return getattr(getattr(obj, "animation_data", None), "action", None)


def _posable_bones(armature) -> set[str]:
    return {bone.name for bone in getattr(getattr(armature, "data", None), "bones", ()) or ()}


def _rig_for_clip(source, link_id: str):
    """The rig a clip should move: the chosen one, else the clip's earlier rig, else the only one."""

    armatures = [obj for obj in bpy.data.objects
                 if obj.type == "ARMATURE" and obj is not source and not obj.get("cdmw_reference")]
    active = getattr(getattr(bpy.context.view_layer, "objects", None), "active", None)
    if getattr(active, "type", "") == "MESH":
        active = active.find_armature()
    earlier = [obj for obj in armatures if obj.get("cdmw_link_id") == link_id
               and "animation" in (obj.get("cdmw_role"), obj.get("cdmw_anim_role"))]
    choice = active if active in armatures else (earlier or armatures if len(earlier or armatures) == 1 else [None])[0]
    if choice is None:
        return None
    wanted = _posable_bones(source)
    # A rig that knows few of the bones, such as a horse's for a rider's clip, cannot play it.
    return choice if len(wanted & _posable_bones(choice)) * 2 >= len(wanted) else None


def _move_clip(source, rig) -> None:
    """Hand the clip on `source` over to `rig`; the armature it arrived on is no longer needed."""

    if rig.animation_data is None:
        rig.animation_data_create()
    rig.animation_data.action = _action_of(source)
    if hasattr(rig.animation_data, "action_slot"):
        # A slot is named after the object it was made for, so it is not found by itself here.
        rig.animation_data.action_slot = source.animation_data.action_slot


def _play_clip(glb_path: Path | str, package: Mapping[str, Any], *, link_id: str) -> tuple[list, Any]:
    """Import a clip; return its new objects and, when a rig in the scene took it over, that rig."""

    with _clip_timing(package):
        created = import_glb(glb_path)
    source = next((obj for obj in created if obj.type == "ARMATURE" and _action_of(obj) is not None), None)
    rig = _rig_for_clip(source, link_id) if source is not None else None
    if rig is None:
        return created, None
    _move_clip(source, rig)
    bones = source.data
    remove_objects(created)
    if bones.users == 0:
        bpy.data.armatures.remove(bones)
    return [], rig


def take_off_clip(objects: Iterable) -> None:
    """Remove a clip from the scene. A rig that wears models stays, without the motion."""

    alone = []
    for obj in objects:
        if obj.type != "ARMATURE" or not any(
                item.find_armature() == obj for item in bpy.data.objects if item.type == "MESH"):
            alone.append(obj)
            continue
        if obj.animation_data is not None:
            obj.animation_data.action = None
        for bone in obj.pose.bones:
            bone.matrix_basis.identity()
        for key in ("cdmw_role", "cdmw_anim_role", "cdmw_anim_asset_id", "cdmw_clip_name"):
            if key in obj.keys():
                del obj[key]
    remove_objects(alone)


def load_pulled_animation(glb_path: Path | str, package: Mapping[str, Any], *, link_id: str, generation: int,
                          rig_display: str = protocol.DEFAULT_RIG_DISPLAY) -> list:
    """Play a pulled `.paa` clip on the rig in the scene, or bring in its own rig when none fits."""

    asset_meta = (package.get("assets") or [{"asset_id": "animation"}])[0]
    asset_id = str(asset_meta.get("asset_id") or "animation")
    created, rig = _play_clip(glb_path, package, link_id=link_id)
    if rig is not None:
        loaded = [rig]
        rig["cdmw_link_id"] = link_id
        rig["cdmw_generation"] = int(generation)
    else:
        loaded = _file_animation(created, package, link_id=link_id, generation=generation, rig_display=rig_display)
        for obj in loaded:
            obj["cdmw_asset_id"] = asset_id
    for obj in loaded:
        obj["cdmw_anim_asset_id"] = asset_id
        obj["cdmw_anim_role"] = "animation"
        obj["cdmw_clip_name"] = str(package.get("clip_name") or package.get("source") or "")
        obj["cdmw_source_path"] = str(package.get("source_path") or "")
        obj["cdmw_skeleton_path"] = str(package.get("skeleton_path") or "")
    return loaded


def load_animation(glb_path: Path | str, package: Mapping[str, Any], *, link_id: str, generation: int,
                   rig_display: str = protocol.DEFAULT_RIG_DISPLAY) -> list:
    """Open a clip from the Clip Editor, on the rig it already has here when it was sent before."""

    created, rig = _play_clip(glb_path, package, link_id=link_id)
    if rig is None:
        return _file_animation(created, package, link_id=link_id, generation=generation, rig_display=rig_display)
    rig["cdmw_link_id"] = link_id
    rig["cdmw_generation"] = int(generation)
    rig["cdmw_role"] = "animation"
    return [rig]


def _file_animation(created: list, package: Mapping[str, Any], *, link_id: str, generation: int,
                    rig_display: str = protocol.DEFAULT_RIG_DISPLAY) -> list:
    """Tag a clip's own rig, put it in ``CDMW/<clip>`` and make it the active object."""

    stem = str(package.get("clip_name") or package.get("source") or "Animation")
    root = _collection(ROOT_COLLECTION)
    target = _collection(f"{ROOT_COLLECTION}/{stem}", root)
    _move_to(created, target)
    configure_imported_armatures(created, rig_display=rig_display)
    for obj in created:
        obj["cdmw_link_id"] = link_id
        obj["cdmw_generation"] = int(generation)
        obj["cdmw_asset_id"] = "animation"
        obj["cdmw_role"] = "animation"
    armatures = [obj for obj in created if obj.type == "ARMATURE"]
    focus = armatures[0] if armatures else (created[0] if created else None)
    if focus is not None:
        try:
            if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            for other in bpy.context.view_layer.objects:
                other.select_set(False)
            focus.select_set(True)
            bpy.context.view_layer.objects.active = focus
        except (RuntimeError, ReferenceError, AttributeError):
            pass
    return created


# -- in-place update (`P5`) ---------------------------------------------------------

def swap_mesh_data(target, incoming) -> None:
    """Move `incoming`'s mesh datablock onto the tagged `target`, keeping its object.

    Object.vertex_groups are object-owned while MeshVertex.groups stores group
    indices; synchronize target's vertex_groups names/order to match incoming
    before swapping the mesh datablock so weights stay bound to the right bones.
    """

    if hasattr(target, "vertex_groups") and hasattr(incoming, "vertex_groups"):
        incoming_names = [group.name for group in incoming.vertex_groups]
        target.vertex_groups.clear()
        for group_name in incoming_names:
            target.vertex_groups.new(name=group_name)
    old = target.data
    target.data = incoming.data
    if old.users == 0:
        bpy.data.meshes.remove(old)


def _part_key(obj) -> tuple[str, int] | None:
    source = obj if "cdmw_part_index" in obj.keys() else getattr(obj, "data", None)
    if obj.type != "MESH" or source is None or "cdmw_part_index" not in source.keys():
        return None
    return str(source.get("cdmw_asset_id", "")), int(source["cdmw_part_index"])


def remove_objects(objects: Iterable) -> None:
    """Delete objects and any mesh only they used."""

    for obj in list(objects):
        data = obj.data if obj.type == "MESH" else None
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None and data.users == 0:
            bpy.data.meshes.remove(data)
    bone_shapes.sweep()


class SceneBefore:
    """What the scene held before an import, so that a failed import leaves nothing behind.

    `set_aside` takes a piece out of the way while its replacement loads. `finish` then deletes
    it, and `undo` deletes what the import made and gives the piece back as it was.
    """

    def __init__(self) -> None:
        self._objects = {_id_key(obj) for obj in bpy.data.objects}
        self._collections = {_id_key(collection) for collection in bpy.data.collections}
        self._aside: list[tuple[Any, str, str, str]] = []

    def set_aside(self, objects: Iterable) -> None:
        for obj in objects:
            self._aside.append((obj, str(obj.get("cdmw_link_id") or ""), obj.name, obj.data.name))
            # Without its link nothing takes it for a piece of the scene, and the new one gets its name.
            obj["cdmw_link_id"] = ""
            obj.name = _truncate_id_name(f"cdmw_old_{obj.name}")
            obj.data.name = _truncate_id_name(f"cdmw_old_{obj.data.name}")

    def finish(self) -> None:
        remove_objects(obj for obj, *_rest in self._aside)
        self._aside.clear()

    def undo(self) -> None:
        remove_objects(obj for obj in bpy.data.objects if _id_key(obj) not in self._objects)
        for collection in list(bpy.data.collections):
            if _id_key(collection) not in self._collections and not collection.all_objects:
                bpy.data.collections.remove(collection)
        for obj, link_id, name, mesh_name in self._aside:
            obj["cdmw_link_id"] = link_id
            obj.name = name
            obj.data.name = mesh_name
        self._aside.clear()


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
                if "cdmw_node_name" in obj.keys():
                    target["cdmw_node_name"] = obj["cdmw_node_name"]
                elif obj.name:
                    target["cdmw_node_name"] = obj.name
                if "cdmw_mesh_name" in obj.keys():
                    target["cdmw_mesh_name"] = obj["cdmw_mesh_name"]
                elif obj.data is not None and obj.data.name:
                    target["cdmw_mesh_name"] = obj.data.name
                if "cdmw_matrix" in obj.keys():
                    target["cdmw_matrix"] = obj["cdmw_matrix"]
                else:
                    target["cdmw_matrix"] = [v for column in obj.matrix_world for v in column]
                updated.append(target)
    remove_objects(obj for obj in created if obj.name in bpy.data.objects and obj not in updated)
    return updated


def bring_back_parts(tagged: list, created: list, package: Mapping[str, Any], asset: Mapping[str, Any], *,
                     link_id: str, generation: int) -> list:
    """Of a freshly imported piece, keep the Parts the scene lost and hang them where the others are."""

    here = {_part_key(obj) for obj in tagged}
    lost = tag_objects((obj for obj in created if _part_key(obj) not in here), package, asset,
                       link_id=link_id, generation=generation)
    if not lost:
        return []
    rows = {int(row["part_index"]): row for row in _part_rows(package, str(asset["asset_id"]))}
    for obj in lost:
        row = rows[int(obj["cdmw_part_index"])]
        obj["cdmw_piece"] = str(row.get("piece") or asset["asset_id"])
        shown = str(row.get("piece_display_name") or asset.get("display_name") or "").strip()
        if shown:
            obj["cdmw_display_name"] = shown
    armature = next((rig for rig in (obj.find_armature() for obj in tagged) if rig is not None), None)
    if armature is not None:
        attach_meshes_to_armature(lost, armature)
    home = next(iter(tagged[0].users_collection), None)
    if home is not None:
        _move_to(lost, home)
    return lost


# -- PBR wiring with the DirectX -> OpenGL normal flip ------------------------------

def _upstream_before_flip(socket):
    node = getattr(socket, "node", None)
    if node is None or getattr(node, "label", "") != FLIP_NODE_LABEL or node.type != "COMBINE_COLOR":
        return None
    seen = set()
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if cur.type == "SEPARATE_COLOR" and cur.inputs and cur.inputs[0].is_linked:
            return cur.inputs[0].links[0].from_socket
        for inp in cur.inputs:
            if inp.is_linked:
                src = inp.links[0].from_node
                if getattr(src, "label", "") == FLIP_NODE_LABEL:
                    stack.append(src)
    return None


def has_normal_flip(obj) -> bool:
    """True when any material on `obj` has a CDMW green-flip node chain before a Normal Map."""

    for slot in getattr(obj, "material_slots", ()) or ():
        material = slot.material
        if material is None or not material.use_nodes or material.node_tree is None:
            continue
        for node in material.node_tree.nodes:
            if node.type == "NORMAL_MAP" and "Color" in node.inputs and node.inputs["Color"].is_linked:
                if getattr(node.inputs["Color"].links[0].from_node, "label", "") == FLIP_NODE_LABEL:
                    return True
    return False


@contextmanager
def _bypass_normal_flip(objects: Iterable):
    """Temporarily route raw upstream sockets directly into NORMAL_MAP for glTF export."""

    restorations = []
    seen_trees = set()
    for obj in objects:
        for slot in getattr(obj, "material_slots", ()) or ():
            material = slot.material
            if material is None or not material.use_nodes or material.node_tree is None:
                continue
            tree = material.node_tree
            if tree in seen_trees:
                continue
            seen_trees.add(tree)
            for node in list(tree.nodes):
                if node.type != "NORMAL_MAP":
                    continue
                color = node.inputs.get("Color")
                if color is None or not color.is_linked:
                    continue
                flip_output = color.links[0].from_socket
                upstream = _upstream_before_flip(flip_output)
                if upstream is None:
                    continue
                for link in list(color.links):
                    tree.links.remove(link)
                tree.links.new(upstream, color)
                restorations.append((tree, color, flip_output))
    try:
        yield
    finally:
        for tree, color, flip_output in restorations:
            for link in list(color.links):
                tree.links.remove(link)
            tree.links.new(flip_output, color)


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
        tree = getattr(material, "node_tree", None) if material is not None else None
        if material is None or not getattr(material, "use_nodes", True) or tree is None:
            continue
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

_MODE_RESTORE = {
    "EDIT_MESH": "EDIT",
    "EDIT_ARMATURE": "EDIT",
    "PAINT_WEIGHT": "WEIGHT_PAINT",
    "SCULPT": "SCULPT",
    "PAINT_VERTEX": "VERTEX_PAINT",
    "PAINT_TEXTURE": "TEXTURE_PAINT",
    "POSE": "POSE",
}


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
        restore = _MODE_RESTORE.get(mode)
        if switched and restore and active is not None and active.name in bpy.context.view_layer.objects:
            bpy.context.view_layer.objects.active = active
            if bpy.ops.object.mode_set.poll():
                bpy.ops.object.mode_set(mode=restore)


class _Pause:
    """What `paused_editing` puts back; `forget()` keeps the state the import left instead."""

    restore = True

    def forget(self) -> None:
        self.restore = False


@contextmanager
def paused_editing():
    """Leave Edit, Sculpt or Paint Mode while CDMW changes the scene, then return to it.

    Imported objects take over the selection. Going back to Edit Mode with them selected
    would open them for editing as well, so the selection comes back too.
    """

    pause = _Pause()
    mode = str(getattr(bpy.context, "mode", "OBJECT") or "OBJECT")
    if mode == "OBJECT" or not bpy.ops.object.mode_set.poll():
        yield pause
        return
    view_objects = bpy.context.view_layer.objects
    active = getattr(view_objects.active, "name", "")
    selected = [obj.name for obj in view_objects if obj.select_get()]
    bpy.ops.object.mode_set(mode="OBJECT")
    try:
        yield pause
    finally:
        # The list still has empty places for objects the import removed until Blender catches up.
        bpy.context.view_layer.update()
        view_objects = bpy.context.view_layer.objects
        restore = _MODE_RESTORE.get(mode)
        if pause.restore and restore and active in view_objects:
            for obj in view_objects:
                obj.select_set(obj.name in selected)
            view_objects.active = view_objects[active]
            if bpy.ops.object.mode_set.poll():
                bpy.ops.object.mode_set(mode=restore)


def push_undo(message: str) -> bool:
    """Give a scene change made outside an operator its own Undo step.

    The bridge loads packages from a timer, where Blender records nothing by itself: one
    Ctrl+Z would jump back past every import since the last thing the artist did.
    """

    if getattr(bpy.app, "background", False):
        return False
    windows = getattr(getattr(bpy.context, "window_manager", None), "windows", ()) or ()
    window = next(iter(windows), None)
    if window is None:
        return False
    try:
        with bpy.context.temp_override(window=window):
            bpy.ops.ed.undo_push(message=_truncate_id_name(message))
    except (RuntimeError, TypeError, AttributeError):
        return False
    return True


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


def _truncate_id_name(name: str) -> str:
    encoded = str(name).encode("utf-8")
    if len(encoded) <= 63:
        return str(name)
    cut = encoded[:63]
    while cut:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]
    return str(name)[:63]


@contextmanager
def _source_names(objects: Iterable):
    """Give each Part its source node and mesh names for the export, then restore them."""

    renames = []

    def _hold_prefix(text: str, max_bytes: int = 51) -> str:
        raw = str(text).encode("utf-8")
        if len(raw) <= max_bytes:
            return str(text)
        cut = raw[:max_bytes]
        while cut:
            try:
                return cut.decode("utf-8")
            except UnicodeDecodeError:
                cut = cut[:-1]
        return str(text)[:max_bytes]

    def claim(collection, item, wanted):
        target_name = _truncate_id_name(wanted)
        holder = collection.get(target_name)
        if holder is not None and holder != item:
            renames.append((holder, holder.name))
            holder.name = _truncate_id_name(f"{_hold_prefix(target_name)}__cdmw_hold")
        renames.append((item, item.name))
        item.name = target_name

    try:
        for obj in objects:
            claim(bpy.data.objects, obj, str(obj.get("cdmw_node_name") or obj.name))
            claim(bpy.data.meshes, obj.data, str(obj.get("cdmw_mesh_name") or obj.data.name))
        yield
    finally:
        for item, name in reversed(renames):
            item.name = name


@contextmanager
def _selection(objects: Iterable):
    """Select exactly these objects for an export, wherever the artist has hidden them.

    Blender's exporter takes the selection, and an object in a hidden, excluded or locked
    collection cannot be selected. Such an object is shown and unlocked for the export only.
    """

    view_layer = bpy.context.view_layer
    # A list entry is empty after its object was deleted, until Blender catches up.
    previous = [obj for obj in view_layer.objects if obj is not None and obj.select_get()]
    active = view_layer.objects.active
    mode = bpy.context.mode
    if mode != "OBJECT" and bpy.ops.object.mode_set.poll():
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in previous:
        obj.select_set(False)
    objects = list(objects)
    shown_in = bpy.context.scene.collection
    linked: list = []
    changed: list[tuple[Any, str]] = []
    hidden_eye: list = []
    try:
        for obj in objects:
            for lock in ("hide_viewport", "hide_select"):
                if getattr(obj, lock, False):
                    changed.append((obj, lock))
                    setattr(obj, lock, False)
            if not _can_be_selected(obj, view_layer) and shown_in.objects.get(obj.name) is None:
                shown_in.objects.link(obj)
                linked.append(obj)
        if linked:
            view_layer.update()
        for obj in objects:
            if obj.hide_get():
                hidden_eye.append(obj)
                obj.hide_set(False)
            obj.select_set(True)
        yield
    finally:
        for obj in view_layer.objects:
            if obj is not None:
                obj.select_set(False)
        for obj in hidden_eye:
            obj.hide_set(True)
        for obj, lock in changed:
            setattr(obj, lock, True)
        for obj in linked:
            shown_in.objects.unlink(obj)
        for obj in previous:
            if obj.name in view_layer.objects:
                obj.select_set(True)
        view_layer.objects.active = active
        restore = _MODE_RESTORE.get(mode)
        if restore and active is not None and active.name in view_layer.objects and bpy.ops.object.mode_set.poll():
            bpy.ops.object.mode_set(mode=restore)


def _can_be_selected(obj, view_layer) -> bool:
    """Whether a collection that holds this object is on, shown and not locked in this view layer."""

    def usable(layer, locked: bool, hidden: bool) -> bool:
        collection = layer.collection
        locked = locked or bool(getattr(collection, "hide_select", False))
        hidden = hidden or bool(layer.hide_viewport) or bool(getattr(collection, "hide_viewport", False))
        if not layer.exclude and not locked and not hidden and collection.objects.get(obj.name) is not None:
            return True
        return any(usable(child, locked, hidden) for child in layer.children)

    return usable(view_layer.layer_collection, False, False)


def _json_safe_provenance_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _json_safe_provenance_value(v) for k, v in value.items()}
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _json_safe_provenance_value(value.to_dict())
    if isinstance(value, (list, tuple)):
        return [_json_safe_provenance_value(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def normalize_provenance(raw: Any) -> dict[str, Any] | None:
    """Normalize a `cdmw_game_material` dict, Blender IDPropertyGroup, or JSON string."""

    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return None
        if not isinstance(parsed, Mapping):
            return None
        raw = parsed
    elif hasattr(raw, "to_dict") and callable(raw.to_dict):
        raw = raw.to_dict()
    if not isinstance(raw, Mapping):
        return None
    normalized = _json_safe_provenance_value(raw)
    if not isinstance(normalized, dict):
        return None
    if not (normalized.get("source_mesh_path") or normalized.get("wrapper_name")):
        return None
    return normalized


def material_provenance_of(material: Any) -> dict[str, Any] | None:
    """Read stored CDMW game-material provenance from a Blender material datablock."""

    if material is None:
        return None
    keys = material.keys() if hasattr(material, "keys") else ()
    for key in ("cdmw_game_material_json", "cdmw_game_material"):
        if key in keys:
            parsed = normalize_provenance(material[key])
            if parsed is not None:
                return parsed
    return None


def store_material_provenance(obj: Any, row: Mapping[str, Any] | Iterable[Mapping[str, Any]] | None = None) -> int:
    """Persist `cdmw_game_material_json` on materials of `obj` from glTF extras or package metadata."""

    row_dict: Mapping[str, Any] = {}
    if isinstance(row, Mapping):
        row_dict = row
    elif row is not None:
        by_part = {int(r["part_index"]): r for r in row if isinstance(r, Mapping) and "part_index" in r}
        row_dict = by_part.get(int(obj.get("cdmw_part_index", -1)), {})

    by_name = row_dict.get("material_provenance_by_name")
    primary = normalize_provenance(row_dict.get("material_provenance"))
    slots = list(getattr(obj, "material_slots", ()) or ())
    allow_primary_fallback = len(slots) <= 1
    stored = 0
    for slot in slots:
        mat = getattr(slot, "material", None)
        if mat is None:
            continue
        prov = material_provenance_of(mat)
        if prov is None and isinstance(by_name, Mapping):
            mat_name = str(getattr(mat, "name", "") or "").strip()
            base_name = re.sub(r"\.\d{3}$", "", mat_name)
            for cand in (mat_name, base_name):
                if cand and cand in by_name:
                    prov = normalize_provenance(by_name[cand])
                    if prov is not None:
                        break
        if prov is None and allow_primary_fallback:
            prov = primary
        if prov is None:
            continue
        mat["cdmw_game_material_json"] = json.dumps(prov, separators=(",", ":"))
        stored += 1
    return stored


def _inject_exported_material_provenance(glb_path: Path, exported_meshes: Iterable[Any]) -> None:
    """Patch exported GLB JSON `materials[i].extras.cdmw_game_material` from material IDProperties."""

    by_name: dict[str, dict[str, Any]] = {}
    for obj in exported_meshes:
        for slot in getattr(obj, "material_slots", ()) or ():
            mat = getattr(slot, "material", None)
            if mat is None:
                continue
            prov = material_provenance_of(mat)
            if prov is None:
                continue
            mat_name = str(getattr(mat, "name", "") or "").strip()
            if mat_name:
                by_name.setdefault(mat_name, prov)
                by_name.setdefault(_truncate_id_name(mat_name), prov)
    if not by_name:
        return
    document, binary = glb_verify.parse_glb(glb_path.read_bytes())
    changed = False
    for mat_doc in document.get("materials") or ():
        if not isinstance(mat_doc, dict):
            continue
        mat_name = str(mat_doc.get("name") or "").strip()
        prov = by_name.get(mat_name)
        if prov is None:
            continue
        extras = mat_doc.get("extras")
        if not isinstance(extras, dict):
            extras = {}
            mat_doc["extras"] = extras
        extras["cdmw_game_material"] = dict(prov)
        changed = True
    if changed:
        glb_path.write_bytes(glb_verify.pack_glb_chunks(document, binary))


def export_parts(parts: list, path: Path | str, *, extra_objects: Iterable = ()) -> dict[str, Any]:
    """Export tagged Parts (plus any associated extra meshes and their armature) at Rest Pose (`B6`)."""

    require_features()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part_set = set(parts)
    extras = [obj for obj in extra_objects if obj not in part_set]
    all_meshes = [*parts, *extras]
    armatures = {obj.find_armature() for obj in all_meshes if hasattr(obj, "find_armature")} - {None}
    for obj in all_meshes:
        parent = getattr(obj, "parent", None)
        if parent is not None and getattr(parent, "type", "") == "ARMATURE":
            armatures.add(parent)
    selected = [*all_meshes, *armatures]
    with _rest_pose(all_meshes), _source_names(parts), _selection(selected), _bypass_normal_flip(all_meshes):
        result = bpy.ops.export_scene.gltf(filepath=str(path), **features.PINNED_EXPORT)
    if "FINISHED" not in result:
        raise RuntimeError("Blender's glTF exporter did not finish.")
    _inject_exported_material_provenance(path, all_meshes)
    # Use _truncate_id_name so expected matches the 63-byte datablock name Blender wrote into GLB.
    expected = [{"mesh": _truncate_id_name(str(obj.get("cdmw_mesh_name") or obj.data.name))} for obj in parts]
    return glb_verify.verify_glb_file(path, expected_parts=expected)


def _active_cdmw_link_ids(link_id: str) -> set[str]:
    """Return active non-closed CDMW link IDs so orphaned objects remain selectable as custom models."""

    live_ids: set[str] = {str(link_id)} if link_id else set()
    try:
        from . import session as _session

        for sess in _session.active_sessions():
            lid = getattr(sess, "link_id", None)
            if lid:
                live_ids.add(str(lid))
    except Exception:  # noqa: BLE001 - safe if imported standalone in tests
        pass
    return live_ids


def _is_active_cdmw_part(obj, live_ids: set[str]) -> bool:
    if "cdmw_part_index" not in obj.keys():
        return False
    lid = str(obj.get("cdmw_link_id") or "")
    return bool(lid and lid in live_ids)


def is_startup_cube(obj) -> bool:
    """The cube of Blender's own startup scene, as long as nothing was done to it.

    It lies in every scene that Edit in Blender opens, and it is not the artist's work: the panel
    does not list it and nothing sends it. Moved, edited or given another material, it counts.
    """

    if getattr(obj, "type", "") != "MESH" or getattr(obj, "parent", None) is not None:
        return False
    data = getattr(obj, "data", None)
    points = getattr(data, "vertices", None) or ()
    if len(points) != 8 or len(getattr(data, "polygons", None) or ()) != 6:
        return False
    # Add > Cube makes one without a material, so that one is the artist's.
    if [getattr(slot, "name", "") for slot in getattr(data, "materials", None) or ()] != ["Material"]:
        return False
    if len(getattr(obj, "modifiers", None) or ()) or len(getattr(obj, "vertex_groups", None) or ()):
        return False
    if any(str(key).startswith("cdmw_") for key in obj.keys()):
        return False
    corners = {tuple(round(float(value), 5) for value in point.co) for point in points}
    unmoved = all(abs(float(value) - float(row == column)) < 1e-5
                  for row, values in enumerate(obj.matrix_world) for column, value in enumerate(values))
    return unmoved and len(corners) == 8 and all(abs(value) == 1.0 for corner in corners for value in corner)


def user_models(link_id: str, *, skip: Iterable[str] = ()) -> list:
    """Meshes the artist made: selected ones first, never an active CDMW Part or reference.

    `skip` names meshes that already belong to something else, such as a part added to a piece.
    """

    live_ids = _active_cdmw_link_ids(link_id)
    candidates = [obj for obj in bpy.data.objects if obj.type == "MESH" and not _is_active_cdmw_part(obj, live_ids)
                  and not obj.get("cdmw_reference") and obj.name in bpy.context.view_layer.objects
                  and obj.name not in skip and not is_startup_cube(obj)]
    selected = [obj for obj in candidates if obj.select_get()]
    return selected or candidates


def export_objects(objects: list, path: Path | str) -> dict[str, Any]:
    """Export the artist's own models (and their armature) at Rest Pose, then verify the GLB."""

    require_features()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    armatures = {obj.find_armature() for obj in objects} - {None}
    with _rest_pose(objects), _selection([*objects, *armatures]), _bypass_normal_flip(objects):
        result = bpy.ops.export_scene.gltf(filepath=str(path), **features.PINNED_EXPORT)
    if "FINISHED" not in result:
        raise RuntimeError("Blender's glTF exporter did not finish.")
    _inject_exported_material_provenance(path, objects)
    return glb_verify.verify_glb_file(path)


def export_animation(objects: list, path: Path | str) -> dict[str, Any]:
    """Export the motion of a clip's rig with ``PINNED_ANIMATION_EXPORT`` (animations enabled)."""

    require_features()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rigs = [obj for obj in objects if obj.type == "ARMATURE"]
    selected = list(rigs)
    if not rigs:
        # An older CDMW sends a clip as one object per bone.
        for obj in objects:
            selected.extend(item for item in (obj, *getattr(obj, "children_recursive", ())) if item not in selected)
    options = dict(features.PINNED_ANIMATION_EXPORT)
    if rigs and not any(_action_of(rig) for rig in rigs):
        # Motion from the Nonlinear Animation editor, constraints or drivers alone.
        options["export_animation_mode"] = "SCENE"
    with object_mode(), _selection(selected):
        result = bpy.ops.export_scene.gltf(filepath=str(path), **options)
    if "FINISHED" not in result:
        raise RuntimeError("Blender's glTF animation exporter did not finish.")
    glb_verify.parse_glb(path.read_bytes())
    return {"objects": len(selected)}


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


def _turns_faces(matrix: list[float]) -> bool:
    """Whether a 4x4 matrix, stored column by column, mirrors what it moves."""

    if len(matrix) != 16:
        return False
    (a, b, c), (d, e, f), (g, h, i) = matrix[0:3], matrix[4:7], matrix[8:11]
    return a * (e * i - f * h) - d * (b * i - c * h) + g * (b * f - c * e) < 0


def snapshot(obj) -> dict[str, Any]:
    """Plain facts about one Part for `core.checks.check_part`."""

    try:
        import numpy as np
    except ImportError:
        np = None

    mesh = obj.data
    count = len(mesh.vertices)
    if np is not None and count and hasattr(mesh.vertices, "foreach_get"):
        co = np.empty(count * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", co)
        positions = list(zip(co[0::3].tolist(), co[1::3].tolist(), co[2::3].tolist()))
    else:
        positions = [tuple(v.co) for v in mesh.vertices]
    faces = [list(p.vertices) for p in mesh.polygons]
    ids = None
    attribute = mesh.attributes.get(ID_ATTRIBUTE)
    if attribute is not None and attribute.domain == "POINT" and attribute.data_type in {"FLOAT", "INT"}:
        if np is not None and len(attribute.data) and hasattr(attribute.data, "foreach_get"):
            id_arr = np.empty(len(attribute.data), dtype=np.float64)
            attribute.data.foreach_get("value", id_arr)
            ids = id_arr.tolist()
        else:
            ids = [float(d.value) for d in attribute.data]
    n_loops = len(getattr(mesh, "loops", ()))
    try:
        corner_normals_prop = mesh.corner_normals
    except AttributeError:  # Blender 4.0 and older
        mesh.calc_normals_split()
        if np is not None and n_loops and hasattr(mesh.loops, "foreach_get"):
            nm = np.empty(n_loops * 3, dtype=np.float64)
            mesh.loops.foreach_get("normal", nm)
            corner_normals = list(zip(nm[0::3].tolist(), nm[2::3].tolist(), (-nm[1::3]).tolist()))
        else:
            corner_normals = [(float(loop.normal[0]), float(loop.normal[2]), -float(loop.normal[1])) for loop in mesh.loops]
    else:
        # Transform Blender Z-up normals (x, y, z) to glTF Y-up (x, z, -y) to match source_normals.
        if np is not None and n_loops and hasattr(corner_normals_prop, "foreach_get"):
            nm = np.empty(n_loops * 3, dtype=np.float64)
            corner_normals_prop.foreach_get("vector", nm)
            corner_normals = list(zip(nm[0::3].tolist(), nm[2::3].tolist(), (-nm[1::3]).tolist()))
        else:
            corner_normals = [(float(n.vector[0]), float(n.vector[2]), -float(n.vector[1])) for n in corner_normals_prop]
    corner_uvs = []
    if mesh.uv_layers:
        layer = mesh.uv_layers[0]
        if np is not None and n_loops and len(layer.data) == n_loops and hasattr(layer.data, "foreach_get"):
            uv = np.empty(n_loops * 2, dtype=np.float64)
            layer.data.foreach_get("uv", uv)
            corner_uvs = list(zip(uv[0::2].tolist(), uv[1::2].tolist()))
        else:
            corner_uvs = [tuple(layer.data[i].uv) for i in range(n_loops)]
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
    if baseline:
        transform_changed = any(abs(a - b) > 1e-5 for a, b in zip(baseline, current))
    elif not obj.get("cdmw_reference"):
        scale = tuple(getattr(obj, "scale", (1.0, 1.0, 1.0)) or (1.0, 1.0, 1.0))
        rot_mode = str(getattr(obj, "rotation_mode", "XYZ") or "XYZ")
        if rot_mode == "QUATERNION":
            quat = tuple(getattr(obj, "rotation_quaternion", (1.0, 0.0, 0.0, 0.0)) or (1.0, 0.0, 0.0, 0.0))
            rot_changed = any(abs(a - b) > 1e-5 for a, b in zip(quat, (1.0, 0.0, 0.0, 0.0)))
        elif rot_mode == "AXIS_ANGLE":
            axis_angle = tuple(getattr(obj, "rotation_axis_angle", (0.0, 0.0, 1.0, 0.0)) or (0.0, 0.0, 1.0, 0.0))
            rot_changed = abs(float(axis_angle[0])) > 1e-5
        else:
            euler = tuple(getattr(obj, "rotation_euler", (0.0, 0.0, 0.0)) or (0.0, 0.0, 0.0))
            rot_changed = any(abs(v) > 1e-5 for v in euler)
        transform_changed = any(abs(float(s) - 1.0) > 1e-5 for s in scale) or rot_changed
    else:
        transform_changed = False
    # A turned-over scale makes the exporter turn every face around.
    mirrored = _turns_faces(current) != _turns_faces(baseline)
    slots = {min(int(getattr(p, "material_index", 0)), max(len(getattr(mesh, "materials", ())) - 1, 0)) for p in mesh.polygons}
    shape_keys = []
    if mesh.shape_keys:
        # A key that is on because the file came that way is not an edit: CDMW has the same Basis and key.
        came = dict(mesh.get(SHAPE_VALUES_KEY) or {})
        for key in mesh.shape_keys.key_blocks[1:]:
            value = 0.0 if key.mute else float(key.value)
            if abs(value - float(came.get(key.name, 0.0))) < 1e-6:
                value = 0.0
            shape_keys.append({"name": key.name, "value": value})
    unreturned = [layer.name for layer in mesh.uv_layers[2:]]
    return {
        "object": obj.name, "asset_id": str(obj.get("cdmw_asset_id", "")),
        "part_index": int(obj.get("cdmw_part_index", -1)), "positions": positions, "faces": faces,
        "vertex_ids": ids, "corner_normals": corner_normals, "corner_uvs": corner_uvs, "weights": weights,
        "modifiers": modifiers, "transform_changed": transform_changed, "shape_keys": shape_keys,
        "unreturned": unreturned, "vertex_count": count,
        "mirrored": mirrored, "used_materials": len(slots),
    }


#: Modifier settings that change what Blender shows of the modifier, not the shape it makes.
_MODIFIER_VIEW = {"rna_type", "name", "type", "is_active", "show_expanded", "show_in_editmode", "show_on_cage",
                  "execution_time", "persistent_uid", "use_pin_to_last", "show_group_selector"}


def modifier_state(modifier) -> tuple:
    """The kind and every setting of a modifier, to notice when the artist changes one."""

    kind = str(modifier.type)
    settings: list[tuple[str, Any]] = []
    for prop in getattr(getattr(modifier, "bl_rna", None), "properties", ()):
        # Which rig object a piece hangs on is not an edit: imported pieces come to share one.
        if prop.identifier in _MODIFIER_VIEW or (kind == "ARMATURE" and prop.identifier == "object"):
            continue
        value = getattr(modifier, prop.identifier, None)
        if prop.type == "POINTER":
            settings.append((prop.identifier, str(getattr(value, "name", ""))))
        elif prop.type != "COLLECTION" and not prop.is_readonly:
            settings.append((prop.identifier, tuple(value) if getattr(prop, "is_array", False) else value))
    if kind == "NODES":
        for key in sorted(modifier.keys()):
            value = modifier[key]
            settings.append((key, list(value) if hasattr(value, "__len__") and not isinstance(value, str)
                             else getattr(value, "name", value)))
    return kind, tuple(settings)


def tagged_parts(link_id: str | None = None) -> list:
    rows = []
    for obj in bpy.data.objects:
        if obj.type == "MESH" and "cdmw_part_index" in obj.keys() and not obj.get("cdmw_reference"):
            if link_id is None or obj.get("cdmw_link_id") == link_id:
                rows.append(obj)
    return rows


def _id_key(value: Any) -> int:
    ptr = getattr(value, "as_pointer", None)
    if callable(ptr):
        try:
            raw = int(ptr())
            if raw:
                return raw
        except Exception:  # noqa: BLE001
            pass
    return id(value)


def _rides_on(obj, armature_ids: set[int]) -> bool:
    if getattr(obj, "parent", None) is not None and _id_key(obj.parent) in armature_ids:
        return True
    return any(getattr(mod, "type", "") == "ARMATURE" and getattr(mod, "object", None) is not None
               and _id_key(mod.object) in armature_ids for mod in (getattr(obj, "modifiers", None) or ()))


def associated_extra_objects(parts: Iterable, link_id: str) -> list:
    """Untagged visible user meshes that belong with `parts` (same asset collection, parented, rigged, or co-selected)."""

    parts_list = list(parts)
    if not parts_list:
        return []
    live_ids = _active_cdmw_link_ids(link_id)
    view_layer = getattr(bpy.context, "view_layer", None)
    vl_objects = getattr(view_layer, "objects", None)
    scene_col = getattr(getattr(bpy.context, "scene", None), "collection", None)
    collections_map = getattr(bpy.data, "collections", None)
    root_col = collections_map.get(ROOT_COLLECTION) if hasattr(collections_map, "get") else None
    part_ids = {_id_key(o) for o in parts_list}
    armatures = {
        obj.find_armature() for obj in parts_list if hasattr(obj, "find_armature")
    } - {None}
    for obj in parts_list:
        parent = getattr(obj, "parent", None)
        if parent is not None and getattr(parent, "type", "") == "ARMATURE":
            armatures.add(parent)
    armature_ids = {_id_key(a) for a in armatures}
    shared_starter_rig = any(callable(getattr(a, "get", None)) and bool(a.get("cdmw_rig")) for a in armatures)
    keep_cols: list[Any] = []
    asset_col_ids: set[int] = set()
    for obj in parts_list:
        for col in getattr(obj, "users_collection", None) or ():
            if col is not scene_col and col is not root_col:
                keep_cols.append(col)
                asset_col_ids.add(_id_key(col))
    target_asset_ids = {str(o.get("cdmw_asset_id") or "") for o in parts_list} - {""}
    # A mesh selected together with one piece goes with it. With several selected it could be any of them.
    selected_ids = {
        str(o.get("cdmw_asset_id") or "") for o in getattr(bpy.data, "objects", ()) or ()
        if getattr(o, "type", "") == "MESH" and "cdmw_part_index" in o.keys() and not o.get("cdmw_reference")
        and callable(getattr(o, "select_get", None)) and o.select_get()
    }
    only_this_selected = bool(selected_ids) and selected_ids <= target_asset_ids
    target_char_stems = {str(o.get("cdmw_character_stem") or "") for o in parts_list} - {""}

    shared_by_others = shared_starter_rig and any(
        str(obj.get("cdmw_asset_id") or "") not in target_asset_ids and _is_active_cdmw_part(obj, live_ids)
        and str(obj.get("cdmw_link_id") or "") == str(link_id) and _rides_on(obj, armature_ids)
        for obj in getattr(bpy.data, "objects", ()) or () if getattr(obj, "type", "") == "MESH"
    )

    associated = []
    for obj in getattr(bpy.data, "objects", ()) or ():
        if getattr(obj, "type", "") != "MESH":
            continue
        if _id_key(obj) in part_ids or obj.get("cdmw_reference") or is_startup_cube(obj):
            continue
        is_active = _is_active_cdmw_part(obj, live_ids)
        same_link = str(obj.get("cdmw_link_id") or "") == str(link_id)
        added_to = str(obj.get(ADDED_TO) or "")
        if added_to and not is_active and added_to not in target_asset_ids:
            continue
        if is_active and same_link and str(obj.get("cdmw_asset_id") or "") in target_asset_ids:
            continue
        if vl_objects is not None and getattr(obj, "name", "") not in vl_objects:
            continue
        is_hidden = (
            (callable(getattr(obj, "hide_get", None)) and obj.hide_get())
            or bool(getattr(obj, "hide_viewport", False))
            or (callable(getattr(obj, "visible_get", None)) and not obj.visible_get())
        )
        if is_hidden:
            continue
        in_col = any(_id_key(col) in asset_col_ids for col in (getattr(obj, "users_collection", None) or ()))
        parent_is_part = False
        parent_match = False
        cur = getattr(obj, "parent", None)
        for _ in range(16):
            if cur is None:
                break
            cur_id = _id_key(cur)
            if cur_id in part_ids:
                parent_is_part = True
                parent_match = True
                break
            if cur_id in armature_ids:
                parent_match = True
                break
            cur = getattr(cur, "parent", None)
        arm_mod_match = any(
            getattr(mod, "type", "") == "ARMATURE"
            and getattr(mod, "object", None) is not None
            and _id_key(getattr(mod, "object", None)) in armature_ids
            for mod in (getattr(obj, "modifiers", None) or ())
        )
        co_selected = bool(
            only_this_selected and callable(getattr(obj, "select_get", None)) and obj.select_get()
        )
        if is_active and same_link:
            # Guard same-character siblings and standalone pulls sharing a CDMW Starter Rig from accidental
            # pickup unless explicitly placed into the target collection, parented to a target part, or co-selected.
            obj_char_stem = str(obj.get("cdmw_character_stem") or "")
            if shared_starter_rig or (obj_char_stem and obj_char_stem in target_char_stems):
                if in_col or parent_is_part or co_selected:
                    associated.append(obj)
            elif in_col or parent_match or arm_mod_match or co_selected:
                associated.append(obj)
        elif added_to:
            associated.append(obj)
        elif shared_by_others:
            # Being on the armature says nothing about which of its pieces a mesh belongs to.
            if in_col or parent_is_part or co_selected:
                associated.append(obj)
        elif in_col or parent_match or arm_mod_match or co_selected:
            associated.append(obj)
    return sorted(associated, key=lambda item: str(getattr(item, "name", "")))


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
               dirty_assets: Iterable[str] | None = None,
               extra_mesh_objects: Iterable = ()) -> dict[str, Any]:
    package_parts = list(package.get("parts", ()))
    extras_list = [obj for obj in extra_mesh_objects if obj not in parts]
    if route != "edit":
        # Identity rules judge only same-topology edits; replacement keeps the weight and modifier rules.
        package_parts = [{**row, "vertex_count": -1, "topology": None, "max_influences":
                          checks.ORDINARY_MAX_INFLUENCES if route == "replacement" else row.get("max_influences")}
                         for row in package_parts]
    with object_mode():
        snapshots = [snapshot(obj) for obj in parts]
        extra_snaps = [(obj, snapshot(obj)) for obj in extras_list] if route != "edit" else []
    if route != "edit":
        for snap in snapshots:
            snap["vertex_ids"] = [0.0] * len(snap["positions"]) if snap["vertex_ids"] is None else snap["vertex_ids"]
    included_extra_names = {getattr(obj, "name", "") for obj in extras_list} if route != "edit" else set()
    reported_extras = [name for name in extra_objects(link_id) if name not in included_extra_names]
    findings = checks.check_scene(snapshots, package_parts, extra_objects=reported_extras,
                                  dirty_only=dirty_assets)
    if route != "edit" and extra_snaps:
        asset_skinned = any(bool(row.get("skinned")) and not row.get("weights_omitted") for row in package_parts)
        asset_palette = sorted({str(b) for row in package_parts for b in (row.get("palette") or ())})
        for obj, snap in extra_snaps:
            snap["vertex_ids"] = [0.0] * len(snap["positions"])
            expected = {
                "name": getattr(obj, "name", snap.get("object", "Extra")),
                "vertex_count": -1,
                "skinned": asset_skinned,
                "palette": asset_palette,
                "max_influences": checks.ORDINARY_MAX_INFLUENCES,
            }
            findings.extend(checks.check_part(snap, expected))
    if route != "edit":
        findings = [f for f in findings if f.code not in {"ID_MISSING", "ID_INVALID", "TOPOLOGY_CHANGED",
                                                          "UV_SEAM_ADDED", "HARD_EDGE", "LOOSE_VERTICES"}]
    return checks.summarize(findings, route)


def finite(value: float) -> bool:
    return math.isfinite(value)


__all__ = [
    "SceneBefore", "bring_back_parts", "modifier_state",
    "FLIP_NODE_LABEL", "REFERENCE_COLLECTION", "ROOT_COLLECTION", "TAG_KEYS", "associated_extra_objects",
    "blender_version", "configure_imported_armatures", "export_parts", "extra_objects", "import_glb", "load_asset",
    "load_reference", "material_provenance_of", "normalize_provenance", "option_report", "require_features",
    "run_checks", "set_rig_display_type", "set_viewport_shading", "snapshot", "store_material_provenance",
    "swap_mesh_data", "tag_objects", "tagged_parts", "toggle_rig_visibility", "update_in_place", "wire_pbr_material",
]
