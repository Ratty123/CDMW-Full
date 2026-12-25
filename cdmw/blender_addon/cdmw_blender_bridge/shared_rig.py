"""One armature for every piece of the same character.

Each game file CDMW sends carries its full skeleton, so six pieces of Kliff's outfit used to
bring six identical armatures. A new piece joins the armature that is already there when the
two have the same bones in the same places.
"""

from __future__ import annotations

from typing import Any, Iterable

import bpy

from . import blender_io

#: Metres. Bone positions survive the glTF round trip far closer than this.
TOLERANCE = 1e-3


#: The playable characters' folders under `character/model/1_pc`.
CHARACTERS = {"1_phm": "Kliff", "2_phw": "Damiane", "5_pom": "Oongka"}


def rig_name(source: str) -> str:
    """"Kliff Rig" for anything on Kliff's skeleton, otherwise the file's own name."""

    folders = str(source or "").replace("\\", "/").lower().replace(" ", "/").split("/")
    for folder, character in CHARACTERS.items():
        if folder in folders:
            return f"{character} Rig"
    stem = folders[-1].rsplit(".", 1)[0]
    return f"{stem} Rig" if stem else "CDMW Rig"


def _same_matrix(left, right, tolerance: float = TOLERANCE) -> bool:
    return all(abs(left[row][column] - right[row][column]) <= tolerance for row in range(4) for column in range(4))


def same_rig(left, right) -> bool:
    """Whether two armatures have the same bones, hierarchy and rest pose, at the same place."""

    if left is right:
        return True
    theirs, ours = left.data.bones, right.data.bones
    if len(theirs) != len(ours) or not len(ours) or not _same_matrix(left.matrix_world, right.matrix_world):
        return False
    for bone in ours:
        other = theirs.get(bone.name)
        if other is None or (other.parent.name if other.parent else "") != (bone.parent.name if bone.parent else ""):
            return False
        if not _same_matrix(other.matrix_local, bone.matrix_local):
            return False
    return True


def _is_character_rig(obj, skip) -> bool:
    return (getattr(obj, "type", "") == "ARMATURE" and obj not in skip and not obj.get("cdmw_reference")
            and str(obj.get("cdmw_role") or "") != "animation" and obj.name in bpy.context.scene.objects)


def find_match(armature, *, skip: Iterable = ()) -> Any | None:
    """An armature already in the scene that can stand in for `armature`, shared rigs first."""

    skipped = {armature, *skip}
    candidates = [obj for obj in bpy.data.objects if _is_character_rig(obj, skipped)]
    candidates.sort(key=lambda obj: not obj.get("cdmw_rig"))
    return next((obj for obj in candidates if same_rig(obj, armature)), None)


def rejoin(created: Iterable) -> Any | None:
    """Hang freshly imported meshes on an armature that is already in the scene, if one fits."""

    objects = list(created)
    armatures = [obj for obj in objects if getattr(obj, "type", "") == "ARMATURE"]
    shared = find_match(armatures[0]) if len(armatures) == 1 else None
    if shared is not None:
        blender_io.attach_meshes_to_armature(objects, shared)
    return shared


def join(created: Iterable, *, name: str = "") -> Any | None:
    """Hang freshly imported meshes on the shared armature; make their own the shared one if none fits."""

    objects = list(created)
    shared = rejoin(objects)
    if shared is not None:
        shared["cdmw_rig"] = True
        return shared
    armatures = [obj for obj in objects if getattr(obj, "type", "") == "ARMATURE"]
    if len(armatures) != 1:
        return None
    own = armatures[0]
    own["cdmw_rig"] = True
    if name:
        own.name = blender_io._truncate_id_name(name)
        own.data.name = own.name
    blender_io._move_to([own], blender_io._collection(blender_io.RIG_COLLECTION))
    return own


__all__ = ["CHARACTERS", "find_match", "join", "rejoin", "rig_name", "same_rig"]
