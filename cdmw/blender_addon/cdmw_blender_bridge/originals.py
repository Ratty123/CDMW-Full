"""The untouched mesh of every imported piece: show it over the edit, or go back to it.

Each tagged object keeps a copy of the mesh it was imported with, in a custom property that
points at the mesh datablock. It is saved with the .blend file and never exported.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

import bpy

from . import blender_io

MESH_KEY = "cdmw_original"
GROUPS_KEY = "cdmw_original_groups"
GHOST_KEY = "cdmw_ghost"
GHOST_COLLECTION = "CDMW Compare"
GHOST_MATERIAL = "CDMW Original"
GHOST_COLOR = (0.15, 0.55, 1.0, 0.35)


def remember(objects: Iterable) -> int:
    """Keep a copy of each Part's mesh, weights included, as it came from the game."""

    count = 0
    for obj in objects:
        if getattr(obj, "type", "") != "MESH" or not callable(getattr(obj.data, "copy", None)):
            continue
        previous = obj.get(MESH_KEY)
        copy = obj.data.copy()
        copy.name = blender_io._truncate_id_name(f"{obj.name} (original)")
        obj[MESH_KEY] = copy
        obj[GROUPS_KEY] = json.dumps([group.name for group in obj.vertex_groups])
        if previous is not None and getattr(previous, "users", 1) == 0:
            bpy.data.meshes.remove(previous)
        count += 1
    return count


def original_mesh(obj):
    mesh = obj.get(MESH_KEY)
    return mesh if mesh is not None and hasattr(mesh, "vertices") else None


def has_original(objects: Iterable) -> bool:
    return any(original_mesh(obj) is not None for obj in objects)


def _group_names(obj) -> list[str]:
    try:
        names = json.loads(str(obj.get(GROUPS_KEY) or "[]"))
    except ValueError:
        return []
    return [str(name) for name in names] if isinstance(names, list) else []


def _use_groups(obj, names: Iterable[str]) -> None:
    # Weights point at groups by position, so the names must come back in the same order.
    obj.vertex_groups.clear()
    for name in names:
        obj.vertex_groups.new(name=name)


def _imported_matrix(obj):
    values = list(obj.get("cdmw_matrix", ()))
    if len(values) != 16:
        return None
    from mathutils import Matrix

    return Matrix([values[i * 4:(i + 1) * 4] for i in range(4)])


def revert(objects: Iterable) -> int:
    """Give each Part back the shape, weights and position it was imported with.

    Materials and painted textures stay as they are; they belong to the images, not the mesh.
    """

    count = 0
    for obj in objects:
        source = original_mesh(obj)
        if source is None:
            continue
        old = obj.data
        obj.data = source.copy()
        obj.data.name = old.name
        _use_groups(obj, _group_names(obj))
        for modifier in [m for m in obj.modifiers if m.type != "ARMATURE"]:
            obj.modifiers.remove(modifier)
        matrix = _imported_matrix(obj)
        if matrix is not None:
            obj.matrix_world = matrix
        if old.users == 0:
            bpy.data.meshes.remove(old)
        count += 1
    return count


# -- the see-through copy --------------------------------------------------------

def ghosts(piece: str | None = None) -> list:
    return [obj for obj in bpy.data.objects
            if obj.get(GHOST_KEY) is not None and (piece is None or str(obj.get(GHOST_KEY)) == piece)]


def _ghost_material():
    material = bpy.data.materials.get(GHOST_MATERIAL)
    if material is not None:
        return material
    material = bpy.data.materials.new(GHOST_MATERIAL)
    material.diffuse_color = GHOST_COLOR
    material.use_nodes = True
    shader = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if shader is not None:
        shader.inputs["Base Color"].default_value = (*GHOST_COLOR[:3], 1.0)
        shader.inputs["Alpha"].default_value = GHOST_COLOR[3]
    if hasattr(material, "surface_render_method"):
        material.surface_render_method = "BLENDED"
    elif hasattr(material, "blend_method"):
        material.blend_method = "BLEND"
    return material


def show(objects: Iterable, piece: str) -> list:
    """Draw the untouched meshes of a piece, see-through, on top of the edited ones."""

    hide(piece)
    collection = blender_io._collection(GHOST_COLLECTION)
    collection.hide_select = True
    material = _ghost_material()
    made = []
    for part in objects:
        source = original_mesh(part)
        if source is None:
            continue
        mesh = source.copy()
        mesh.materials.clear()
        mesh.materials.append(material)
        ghost = bpy.data.objects.new(blender_io._truncate_id_name(f"{part.name} (original)"), mesh)
        ghost[GHOST_KEY] = piece
        ghost["cdmw_reference"] = True
        collection.objects.link(ghost)
        _use_groups(ghost, _group_names(part))
        armature = part.find_armature()
        if armature is not None:
            modifier = ghost.modifiers.new(name="Armature", type="ARMATURE")
            modifier.object = armature
        ghost.matrix_world = _imported_matrix(part) or part.matrix_world.copy()
        ghost.hide_select = True
        ghost.hide_render = True
        ghost.show_in_front = False
        made.append(ghost)
    return made


def hide(piece: str | None = None) -> int:
    doomed = ghosts(piece)
    blender_io.remove_objects(doomed)
    collection = bpy.data.collections.get(GHOST_COLLECTION)
    if collection is not None and not collection.objects:
        bpy.data.collections.remove(collection)
    return len(doomed)


# -- how far the edit moved ------------------------------------------------------

def difference(objects: Iterable) -> dict[str, Any]:
    """Moved vertices, the largest move in metres and the change in triangles."""

    import numpy as np

    moved = total = 0
    largest = 0.0
    triangles = before_triangles = 0
    for obj in objects:
        source, mesh = original_mesh(obj), obj.data
        triangles += len(mesh.loops) - 2 * len(mesh.polygons)
        if source is None:
            continue
        before_triangles += len(source.loops) - 2 * len(source.polygons)
        total += len(mesh.vertices)
        if len(source.vertices) != len(mesh.vertices) or not len(mesh.vertices):
            continue
        rows = []
        for data in (source, mesh):
            values = np.empty(len(data.vertices) * 3, dtype=np.float32)
            data.vertices.foreach_get("co", values)
            rows.append(values.reshape(-1, 3))
        distance = np.linalg.norm(rows[1] - rows[0], axis=1)
        moved += int((distance > 1e-5).sum())
        largest = max(largest, float(distance.max()))
    return {"vertices": total, "moved": moved, "largest_move": round(largest, 5),
            "triangles": triangles, "original_triangles": before_triangles}


__all__ = ["GHOST_KEY", "MESH_KEY", "difference", "ghosts", "has_original", "hide", "original_mesh", "remember",
           "revert", "show"]
