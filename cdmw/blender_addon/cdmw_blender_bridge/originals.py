"""The untouched mesh of every imported piece: show it over the edit, or go back to it.

Each tagged object keeps a copy of the mesh it was imported with, in a custom property that
points at the mesh datablock. It is saved with the .blend file and never exported.
"""

from __future__ import annotations

from typing import Any, Iterable

import bpy

from . import blender_io

MESH_KEY = "cdmw_original"
#: On that copy: the names of its weight groups, which a mesh without an object cannot tell.
GROUPS_KEY = "cdmw_groups"
GHOST_KEY = "cdmw_ghost"
GHOST_COLLECTION = "CDMW Compare"
GHOST_MATERIAL = "CDMW Original"
GHOST_COLOR = (0.15, 0.55, 1.0, 0.35)


def remember(objects: Iterable) -> int:
    """Keep a copy of each Part's mesh, weights and their groups included, as it came from the game."""

    count = 0
    for obj in objects:
        if getattr(obj, "type", "") != "MESH" or not callable(getattr(obj.data, "copy", None)):
            continue
        previous = obj.get(MESH_KEY)
        copy = obj.data.copy()
        copy.name = blender_io._truncate_id_name(f"{obj.name} (original)")
        copy[GROUPS_KEY] = [group.name for group in getattr(obj, "vertex_groups", ())]
        obj[MESH_KEY] = copy
        if previous is not None and getattr(previous, "users", 1) == 0:
            bpy.data.meshes.remove(previous)
        count += 1
    return count


def original_mesh(obj):
    mesh = obj.get(MESH_KEY)
    return mesh if mesh is not None and hasattr(mesh, "vertices") else None


def has_original(objects: Iterable) -> bool:
    return any(original_mesh(obj) is not None for obj in objects)


def _imported_matrix(obj):
    values = list(obj.get("cdmw_matrix", ()))
    if len(values) != 16:
        return None
    from mathutils import Matrix

    return Matrix([values[i * 4:(i + 1) * 4] for i in range(4)])


def drop_object_edits(objects: Iterable) -> None:
    """Take off what an artist added to the objects themselves: modifiers, and moving them as a whole."""

    for obj in objects:
        for modifier in [m for m in obj.modifiers if m.type != "ARMATURE"]:
            obj.modifiers.remove(modifier)
        matrix = _imported_matrix(obj)
        if matrix is not None:
            obj.matrix_world = matrix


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
        # The names of the weight groups live on the mesh, so they come back with it.
        obj.data = source.copy()
        obj.data.name = old.name
        drop_object_edits([obj])
        if old.users == 0:
            bpy.data.meshes.remove(old)
        count += 1
    return count


def world_shape(obj):
    """Points and triangles of the untouched mesh in the world, in the pose the rig has now, or None."""

    import numpy as np

    mesh = original_mesh(obj)
    if mesh is None or not len(mesh.polygons):
        return None
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    mesh.calc_loop_triangles()
    triangles = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", triangles)
    matrix = np.array(_imported_matrix(obj) or obj.matrix_world, dtype=np.float64)
    rest = points.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
    return _follow_rig(rest, mesh, obj.find_armature()), triangles.reshape(-1, 3)


#: Mesh name -> (its address, vertex, group and weight of every influence). Reading them is the slow part.
_weights: dict[str, tuple] = {}


def _influences(mesh) -> tuple:
    import numpy as np

    known = _weights.get(mesh.name)
    if known is not None and known[0] == mesh.as_pointer():
        return known[1:]
    rows = [(vertex.index, entry.group, entry.weight) for vertex in mesh.vertices for entry in vertex.groups]
    table = np.array(rows, dtype=np.float64).reshape(-1, 3)
    found = table[:, 0].astype(np.int64), table[:, 1].astype(np.int64), table[:, 2]
    if len(_weights) > 200:
        _weights.clear()
    _weights[mesh.name] = (mesh.as_pointer(), *found)
    return found


def _follow_rig(points, mesh, armature):
    """The same points after the rig moved them, worked out like Blender's Armature modifier."""

    import numpy as np

    names = list(mesh.get(GROUPS_KEY, ()))
    if armature is None or not names or all(_is_rest(bone) for bone in armature.pose.bones):
        return points
    world = np.array(armature.matrix_world, dtype=np.float64)
    back = np.linalg.inv(world)
    moves = np.zeros((len(names), 4, 4))
    known = np.zeros(len(names), dtype=bool)
    for index, name in enumerate(names):
        bone = armature.pose.bones.get(name)
        if bone is not None and bone.bone.use_deform:
            moves[index] = world @ np.array(bone.matrix @ bone.bone.matrix_local.inverted()) @ back
            known[index] = True
    vertex, group, weight = _influences(mesh)
    keep = (group < len(names)) & (weight > 0)
    keep[keep] = known[group[keep]]
    vertex, group, weight = vertex[keep], group[keep], weight[keep]
    padded = np.concatenate([points, np.ones((len(points), 1))], axis=1)
    each = np.einsum("nij,nj->ni", moves[group], padded[vertex])[:, :3] * weight[:, None]
    total = np.bincount(vertex, weights=weight, minlength=len(points))
    summed = np.stack([np.bincount(vertex, weights=each[:, axis], minlength=len(points)) for axis in range(3)], axis=1)
    return np.where(total[:, None] > 0, summed / np.maximum(total, 1e-9)[:, None], points)


def _is_rest(bone) -> bool:
    basis = bone.matrix_basis
    return all(abs(basis[i][j] - (1.0 if i == j else 0.0)) < 1e-6 for i in range(4) for j in range(4))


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


__all__ = ["GHOST_KEY", "MESH_KEY", "difference", "drop_object_edits", "ghosts", "has_original", "hide", "original_mesh", "remember",
           "revert", "show", "world_shape"]
