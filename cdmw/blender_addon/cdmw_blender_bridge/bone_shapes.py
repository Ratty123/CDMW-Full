"""The Connected rig display: every bone is drawn as lines to the bones the skeleton goes on through.

A game bone does not point at its child, so Blender's own sticks lie across the limbs. Turning
the bones would change the axes that animations are stored in, and a clip sent back would twist
the character. The bones therefore stay as the game has them and only get a custom shape. Edit
Mode does not draw custom shapes and shows the real bones.
"""

from __future__ import annotations

from typing import Any

import bpy

#: Marks the shape objects. They are in no scene, so they are not listed, selected or exported.
KEY = "cdmw_bone_shape"
#: Metres. A child this close to its parent gets no line.
SAME_PLACE = 1e-3
#: A bone with more end bones than this, such as the one that holds a face, gets no line to them.
MAX_END_BONES = 4
LINE_WIDTH = 2.5
#: Size of the mark on a bone without a line, as a part of the size of the rig.
MARK_SIZE = 0.003


def _is_shape(obj) -> bool:
    return obj is not None and obj.get(KEY) is not None


def _line_ends(bone) -> list:
    """The child bones that get a line: those that go on, or a few end bones when none does."""

    children = [child for child in bone.children if child.children]
    if not children and len(bone.children) <= MAX_END_BONES:
        children = list(bone.children)
    return [child for child in children if (child.head_local - bone.head_local).length > SAME_PLACE]


def _new_shape(name: str, points: list, edges: list):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, edges, [])
    shape = bpy.data.objects.new(name, mesh)
    shape[KEY] = True
    return shape


def _new_mark(size: float):
    points = [tuple(size * sign if axis == at else 0.0 for at in range(3)) for axis in range(3) for sign in (1, -1)]
    edges = [(a, b) for a in range(6) for b in range(a + 1, 6) if a // 2 != b // 2]
    return _new_shape("CDMW Bone Mark", points, edges)


def connect(armature) -> int:
    """Draw the bones of `armature` connected; returns how many got lines.

    A shape somebody else gave a bone stays.
    """

    clear(armature)
    pose_bones = [pose_bone for pose_bone in getattr(getattr(armature, "pose", None), "bones", None) or ()
                  if pose_bone.custom_shape is None]
    if not pose_bones:
        return 0
    heads = [bone.head_local for bone in armature.data.bones]
    size = max(max(head[axis] for head in heads) - min(head[axis] for head in heads) for axis in range(3))
    mark, connected = None, 0
    for pose_bone in pose_bones:
        bone = pose_bone.bone
        ends = _line_ends(bone)
        if ends:
            to_bone = bone.matrix_local.inverted()
            points = [(0.0, 0.0, 0.0), *(to_bone @ child.head_local for child in ends)]
            shape = _new_shape("CDMW Bone Lines", points, [(0, index) for index in range(1, len(points))])
            connected += 1
        else:
            shape = mark = mark or _new_mark(max(size * MARK_SIZE, SAME_PLACE))
        pose_bone.custom_shape = shape
        pose_bone.use_custom_shape_bone_size = False
        pose_bone.custom_shape_wire_width = LINE_WIDTH
    armature.data.show_bone_custom_shapes = True
    return connected


def clear(armature) -> None:
    """Take the lines off again, so that Blender draws the bones itself."""

    for pose_bone in getattr(getattr(armature, "pose", None), "bones", None) or ():
        if _is_shape(pose_bone.custom_shape):
            pose_bone.custom_shape = None
            pose_bone.use_custom_shape_bone_size = True
            pose_bone.custom_shape_wire_width = 1.0
    sweep()


def is_connected(armature) -> bool:
    return any(_is_shape(pose_bone.custom_shape)
               for pose_bone in getattr(getattr(armature, "pose", None), "bones", None) or ())


def sweep() -> None:
    """Delete the shapes of rigs that are gone."""

    left: list[Any] = [obj for obj in bpy.data.objects if _is_shape(obj) and obj.users == 0]
    meshes = [obj.data for obj in left]
    if left:
        bpy.data.batch_remove(left)
    meshes = [mesh for mesh in meshes if mesh.users == 0]
    if meshes:
        bpy.data.batch_remove(meshes)


__all__ = ["KEY", "clear", "connect", "is_connected", "sweep"]
