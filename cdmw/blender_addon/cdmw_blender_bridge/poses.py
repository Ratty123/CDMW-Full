"""Built-in CDMW Test Poses in Blender: viewport preview only.

CDMW sends, per pose, each bone's model-space delta from rest (sampled from a
game clip). This module turns it into a pose-bone matrix on the linked
armature. Sending always exports at Rest (`blender_io._rest_pose`), so a pose
never reaches CDMW; the user's chosen pose comes back afterwards.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

import bpy
from mathutils import Matrix

#: glTF / CDMW is Y-up, Blender is Z-up: Blender = AXIS @ glTF @ AXIS^-1.
AXIS = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))


def pose_names(package: Mapping[str, Any]) -> list[str]:
    poses = (package.get("test_poses") or {})
    return list(poses.get("order") or ["Rest"])


def _matrix(values) -> Matrix:
    rows = [[float(values[c * 4 + r]) for c in range(4)] for r in range(4)]
    return Matrix(rows)


def armatures_of(objects: Iterable) -> list:
    return sorted({obj.find_armature() for obj in objects if obj.type == "MESH"} - {None}, key=lambda a: a.name)


def apply_pose(objects: Iterable, package: Mapping[str, Any], name: str) -> int:
    """Pose the armatures of `objects`; returns how many bones moved. "Rest" clears the pose."""

    poses = (package.get("test_poses") or {}).get("poses") or {}
    if name not in poses and name != "Rest":
        raise KeyError(f"CDMW sent no {name!r} pose.")
    deltas = poses.get(name) or {}
    moved = 0
    inverse_axis = AXIS.inverted()
    for armature in armatures_of(objects):
        for pose_bone in armature.pose.bones:
            pose_bone.matrix_basis = Matrix.Identity(4)
        if name == "Rest":
            armature["cdmw_test_pose"] = "Rest"
            continue
        bpy.context.view_layer.update()
        # Parents first, so a child's matrix is set against its parent's new pose.
        for pose_bone in sorted(armature.pose.bones, key=lambda b: len(b.parent_recursive)):
            values = deltas.get(pose_bone.name)
            if values is None:
                continue
            delta = AXIS @ _matrix(values) @ inverse_axis
            pose_bone.matrix = delta @ pose_bone.bone.matrix_local
            bpy.context.view_layer.update()
            moved += 1
        armature["cdmw_test_pose"] = name
    return moved


def active_pose(objects: Iterable) -> str:
    for armature in armatures_of(objects):
        return str(armature.get("cdmw_test_pose", "Rest"))
    return "Rest"


__all__ = ["AXIS", "active_pose", "apply_pose", "armatures_of", "pose_names"]
